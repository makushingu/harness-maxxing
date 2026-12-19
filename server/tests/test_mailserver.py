"""The mail server (maxxing/mailserver): its data and the maps the daemons read, DNS records, install / uninstall,
checks, mailboxes on the E-mail page, the API. The system side is dry (conftest: MAXXING_MAILSERVER_DRY, own folders):
no package, no service, no network."""
from __future__ import annotations

import json
import os
import stat

import pytest
from _conn_helpers import _Server

from maxxing import config, mail, mailserver, vault
from maxxing.infra import providers
from maxxing.mailserver import checks, journal, store, system


@pytest.fixture
def ms(mx, monkeypatch, tmp_path):
    """A fake Caddy and no network: ready for install()."""
    d = tmp_path / "caddy"
    d.mkdir()
    (d / "Caddyfile").write_text("")
    binary = tmp_path / "fake-caddy"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    for k, v in (("MAXXING_CADDY_DIR", str(d)), ("MAXXING_CADDY_BIN", str(binary)), ("MAXXING_CADDY_RELOAD", "true"),
                 ("MAXXING_CADDY_API", "http://127.0.0.1:9"), ("MAXXING_CADDYFILE", str(d / "nothing"))):
        monkeypatch.setenv(k, v)
    config.update_config(public_url="https://ui.example.com")
    monkeypatch.setattr(checks, "public_ipv4", lambda: "203.0.113.7")
    monkeypatch.setattr(checks, "outbound25", lambda: False)
    monkeypatch.setattr(checks, "ptr", lambda ip, host: {"ok": False, "found": "static.example.net"})
    monkeypatch.setattr(providers, "cf_point", lambda host, ip: {"done": False, "message": "no key"})
    monkeypatch.setattr(providers, "cf_zones_of", lambda names: {})
    return d


def _etc(name: str) -> str:
    return (store.etc() / name).read_text()


def test_nothing_exists_before_install(mx):
    st = mailserver.status()
    assert st.pop("public") in (True, False)                              # does this machine have a public address?
    assert st == {"installed": False, "unsupported": None, "reason": None, "unfinished": False}
    with pytest.raises(store.MailServerError) as e:
        store.list_mailboxes()
    assert e.value.code == "not_installed" and not store.installed()      # reading never creates the database


def test_install_writes_the_configuration_and_decides_sending(ms):
    st = mailserver.install("Example.com")
    assert st["installed"] and st["host"] == "mail.example.com" and st["ip"] == "203.0.113.7"
    assert [d["name"] for d in st["domains"]] == ["example.com"] and st["domains"][0]["ok"] is None
    assert st["sending"]["mode"] == "blocked" and st["certificate"] == "temporary"
    main = (system.etc() / "postfix" / "main.cf").read_text()
    assert "myhostname = mail.example.com" in main and f"texthash:{store.root()}/etc/domains" in main
    assert "__" not in main + (system.etc() / "dovecot" / "dovecot.conf").read_text()
    assert (system.etc() / "mailname").read_text() == "mail.example.com\n"
    assert _etc("domains") == "example.com OK\n"
    assert "mail.example.com {" in (ms / "sites" / "mail-server.caddy").read_text()   # the address that gets the certificate
    assert stat.S_IMODE((store.root() / "email.db").stat().st_mode) == 0o600
    with pytest.raises(store.MailServerError) as e:
        mailserver.install("example.org")
    assert e.value.code == "exists"


def test_the_certificate_of_caddy_is_used_as_soon_as_it_exists(ms, monkeypatch, tmp_path):
    mailserver.install("example.com")
    certs = tmp_path / "_system" / "caddy-certs" / "acme" / "mail.example.com"
    certs.mkdir(parents=True)
    (certs / "mail.example.com.crt").write_text("crt")
    (certs / "mail.example.com.key").write_text("key")
    assert mailserver.status()["certificate"] == "valid"
    assert os.readlink(store.root() / "certs" / "privkey.pem") == str(certs / "mail.example.com.key")


def test_the_temporary_certificate_is_made_again_before_it_ends(ms, monkeypatch):
    d = store.root() / "certs"
    assert system.link_cert("mail.example.com")["changed"]
    (d / "selfsigned.crt").write_text("crt")                                   # what openssl writes (dry here)
    (d / "selfsigned.key").write_text("key")
    ran = []

    def sh(*cmd, **k):
        ran.append(cmd[:2])
        return (1, "Certificate will expire") if "-checkend" in cmd else (0, "")
    monkeypatch.setattr(system, "_sh", sh)
    assert system.link_cert("mail.example.com") == {"real": False, "changed": True}
    assert ("openssl", "req") in ran


def test_the_certificate_found_while_waiting_reloads_the_daemons(ms, monkeypatch):
    calls = iter([{"real": False, "changed": False}, {"real": True, "changed": True}, {"real": True, "changed": False}])
    monkeypatch.setattr(system, "link_cert", lambda host: next(calls))
    monkeypatch.setattr(mailserver.time, "sleep", lambda s: None)
    assert mailserver._await_certificate("mail.example.com", 12)      # changed in the loop, not on the last call
    monkeypatch.setattr(system, "link_cert", lambda host: {"real": True, "changed": False})
    assert not mailserver._await_certificate("mail.example.com", 12)


def test_a_new_mail_name_never_keeps_the_certificate_of_the_old_one(ms, tmp_path):
    old = tmp_path / "_system" / "caddy-certs" / "acme" / "mail.old.com"
    old.mkdir(parents=True)
    (old / "mail.old.com.crt").write_text("crt")
    (old / "mail.old.com.key").write_text("key")
    d = store.root() / "certs"
    assert system.link_cert("mail.old.com") == {"real": True, "changed": True}
    assert system.link_cert("mail.new.com") == {"real": False, "changed": True}   # a self-signed one of the new name
    assert os.readlink(d / "fullchain.pem") == str(d / "selfsigned.crt")
    assert (d / "selfsigned.host").read_text() == "mail.new.com"
    (d / "selfsigned.crt").write_text("crt")                                   # what openssl writes (dry here)
    (d / "selfsigned.key").write_text("key")
    assert system.link_cert("mail.new.com") == {"real": False, "changed": False}
    assert system.link_cert("mail.other.com")["changed"]                          # nor the self-signed one of another


@pytest.mark.parametrize("bad", ["x\x00y@example.net", "x\x7fy@example.net", "xy@exa\x00mple.net",
                                 "xy@exa\x7fmple.net", "x\x1by@example.net"])
def test_a_control_character_in_an_address_is_refused(bad):
    """A NUL or DEL would be written as-is into the aliases map Postfix reads (radar rdc50fd37)."""
    with pytest.raises(store.MailServerError) as e:
        store.clean_email(bad)
    assert e.value.code == "invalid"

def test_mailboxes_aliases_and_the_maps(ms):
    mailserver.install("example.com")
    a = store.add_mailbox("Ann@Example.com", name="Ann")
    assert a["address"] == "ann@example.com" and len(a["password"]) >= 15
    store.add_mailbox("bob@example.com", "a-long-password")
    store.set_alias("hello@example.com", ["bob@example.com", "out@example.net"])
    store.set_alias("@example.com", ["ann@example.com"])
    assert _etc("mailboxes") == "ann@example.com example.com/ann/\nbob@example.com example.com/bob/\n"
    aliases = _etc("aliases").splitlines()
    assert "postmaster@example.com ann@example.com" in aliases and "abuse@example.com ann@example.com" in aliases
    assert "hello@example.com bob@example.com,out@example.net" in aliases and "@example.com ann@example.com" in aliases
    senders = dict(line.split(" ", 1) for line in _etc("senders").splitlines())
    assert senders["hello@example.com"] == "bob@example.com" and "@example.com" not in senders   # who may send as what
    passwd = _etc("passwd")
    assert "ann@example.com:{SHA512-CRYPT}$6$" in passwd and a["password"] not in passwd
    assert stat.S_IMODE((store.etc() / "passwd").stat().st_mode) == 0o640
    for bad, code in (("ann@example.com", "exists"), ("hello@example.com", "exists"), ("x@example.org", "not_found"),
                      ("bad address@example.com", "invalid")):
        with pytest.raises(store.MailServerError) as e:
            store.add_mailbox(bad)
        assert e.value.code == code
    with pytest.raises(store.MailServerError):
        store.add_mailbox("carl@example.com", "short")
    store.remove_mailbox("bob@example.com")
    aliases = _etc("aliases")
    assert "hello@example.com out@example.net" in aliases and "bob@" not in _etc("mailboxes")


def test_dns_records(ms):
    mailserver.install("example.com")
    rec = {(r["type"], r["name"]): r for r in store.dns("example.com", "203.0.113.7")}
    assert rec[("A", "mail.example.com")]["value"] == "203.0.113.7"
    assert rec[("MX", "example.com")]["value"] == "mail.example.com" and rec[("MX", "example.com")]["priority"] == 10
    assert rec[("TXT", "example.com")]["value"] == "v=spf1 mx ~all"
    sel = store.domain("example.com")["selector"]
    assert rec[("TXT", f"{sel}._domainkey.example.com")]["value"].startswith("v=DKIM1; k=rsa; p=MII")
    assert not rec[("SRV", "_imaps._tcp.example.com")]["required"]


def test_an_install_that_had_a_relay_sends_directly_again(ms):
    mailserver.install("example.com")
    store.set_setting("relay_host", "smtp.relay.example")
    store.set_setting("relay_password", "secret")
    (store.etc() / "relay_password").write_text("[smtp.relay.example]:587 user:secret\n")
    assert store._drop_relay()["relayhost"] == ""                         # the Postfix parameters to reset
    assert not (store.etc() / "relay_password").exists() and store.setting("relay_host") == ""
    assert store.setting("relay_password") == "" and store._drop_relay() == {}
    assert "relay" not in mailserver.status() and "relayhost" not in (system.CONF / "main.cf").read_text()


def test_checks_are_kept_and_only_run_when_asked(ms, monkeypatch):
    mailserver.install("example.com")
    calls = []

    def dns(domain, host, ip, selector, dkim_key=""):
        calls.append(domain)
        return {k: {"ok": k != "dmarc", "found": "v=spf1 mx ~all" if k == "spf" else ""} for k in ("a", "mx", "spf", "dkim", "dmarc")}
    monkeypatch.setattr(checks, "dns", dns)
    mailserver.status()
    assert calls == []                                                   # looking at the page checks nothing
    d = mailserver.check("example.com")["domains"][0]
    assert calls == ["example.com"] and d["ok"] is False and d["checked"]
    assert {r["kind"]: r["ok"] for r in d["records"] if r["required"]} == {"a": True, "mx": True, "spf": True, "dkim": True, "dmarc": False}
    monkeypatch.setattr(checks, "dns", lambda *a: {k: {"ok": True, "found": "v=spf1 mx ~all"} for k in ("a", "mx", "spf", "dkim", "dmarc")})
    monkeypatch.setattr(checks, "outbound25", lambda: True)
    st = mailserver.check()
    assert st["domains"][0]["ok"] is True and st["sending"]["mode"] == "direct" and st["sending"]["ptr"]["ok"] is False
    assert st["receiving"]["ports"] == {"25": True, "587": True, "993": True} and st["receiving"]["checked"]
    assert st["receiving"]["last"] is None and st["receiving"]["public"] in (True, False)
    monkeypatch.setattr(checks, "outbound25", lambda: False)
    assert mailserver.check()["sending"]["mode"] == "blocked"            # the hosting provider closes port 25
    with pytest.raises(store.MailServerError) as e:
        mailserver.check("example.org")
    assert e.value.code == "not_found"
    assert mailserver.check("Example.COM.")["domains"][0]["checked"]   # as typed, or as read in a mail address


def test_a_mailbox_is_on_the_email_page_with_its_password(ms):
    mailserver.install("example.com")
    box = mailserver.create_mailbox("ann@example.com", "Ann")
    acc = next(a for a in mail.list_accounts() if a["address"] == "ann@example.com")
    assert box["account"] == acc["id"] and (acc["smtp_port"], acc["smtp_tls"], acc["imap_port"]) == (587, "starttls", 993)
    assert acc["imap_host"] == "mail.example.com" and mailserver.mailbox_password("ann@example.com") == box["password"]
    new = mailserver.set_password("ann@example.com")
    assert new["password"] != box["password"] and vault.get(mail.password_key(acc["id"])) == new["password"]
    mailserver.delete_mailbox("ann@example.com", purge=True)
    assert not mail.list_accounts() and store.list_mailboxes() == []


def test_a_new_password_or_a_removed_mailbox_signs_its_apps_out(ms, monkeypatch):
    mailserver.install("example.com")
    mailserver.create_mailbox("ann@example.com", password="a-long-password")
    ran = []
    monkeypatch.setattr(system, "_sh", lambda *cmd, **k: ran.append(" ".join(cmd)) or (
        (75, "no such user") if cmd[0] == "doveadm" else (0, "")))
    mailserver.set_password("ann@example.com")
    mailserver.delete_mailbox("Ann@example.com")
    assert [c for c in ran if c.startswith("doveadm")] == ["doveadm kick ann@example.com"] * 2


def test_domains(ms):
    mailserver.install("example.com")
    mailserver.add_domain("example.org")
    store.add_mailbox("ann@example.org")
    with pytest.raises(store.MailServerError) as e:
        mailserver.remove_domain("example.org")
    assert e.value.code == "in_use"
    # the server's notices go to the postmaster@ of the oldest domain with a mailbox
    assert "postmaster@mail.example.com postmaster@example.org" in _etc("aliases").splitlines()
    mailserver.remove_domain("example.com")                              # the first domain can go: the mail name stays
    assert [d["name"] for d in store.list_domains()] == ["example.org"] and store.host() == "mail.example.com"
    store.remove_mailbox("ann@example.org")
    with pytest.raises(store.MailServerError) as e:
        mailserver.remove_domain("example.org")                          # the last one stays, even empty
    assert e.value.code == "in_use" and "last domain" in e.value.message
    assert [d["name"] for d in store.list_domains()] == ["example.org"] and list(store.dkim_dir().glob("example.org.*"))
    store.add_mailbox("ann@example.org")
    mailserver.add_domain("example.com")
    store.remove_mailbox("ann@example.org")
    mailserver.remove_domain("example.org")
    assert [d["name"] for d in store.list_domains()] == ["example.com"] and "example.org" not in _etc("aliases")
    assert "postmaster@mail.example.com postmaster@example.com" in _etc("aliases").splitlines()
    assert not list(store.dkim_dir().glob("example.org.*"))


def test_two_removals_at_once_never_remove_the_last_domain(ms):
    mailserver.install("example.com")
    mailserver.add_domain("example.org")
    errors = []
    for name in ("example.com", "example.org"):           # two requests that each saw two domains, run in turn
        try:
            store.remove_domain(name)
        except store.MailServerError as e:
            errors.append(e.code)
    assert errors == ["in_use"] and [d["name"] for d in store.list_domains()] == ["example.org"]


def test_uninstall_keeps_the_mail_and_install_brings_it_back(ms):
    mailserver.install("example.com")
    mailserver.create_mailbox("ann@example.com")
    (store.mail_dir() / "example.com" / "ann").mkdir(parents=True)
    mailserver.uninstall()
    assert not store.installed() and not mail.list_accounts() and not (ms / "sites" / "mail-server.caddy").exists()
    assert (store.mail_dir() / "example.com" / "ann").is_dir()
    st = mailserver.install("example.com")
    assert st["domains"][0]["mailboxes"] == 1 and [b["address"] for b in store.list_mailboxes()] == ["ann@example.com"]
    mailserver.uninstall(purge=True)
    assert [f.name for f in store.root().iterdir()] == ["installed-by-harness"]    # the packages are still ours
    assert mailserver.install("example.com")["domains"][0]["mailboxes"] == 0


def test_uninstall_puts_back_what_was_there_and_removes_what_was_not(ms):
    main, master = system.etc() / "postfix" / "main.cf", system.etc() / "postfix" / "master.cf"
    main.parent.mkdir(parents=True, exist_ok=True)
    master.write_text("# the distribution's own\n")
    main.unlink(missing_ok=True)
    mailserver.install("example.com")
    assert system.OURS in main.read_text() and system.OURS in master.read_text()
    mailserver.uninstall()
    assert not main.exists() and master.read_text() == "# the distribution's own\n"
    mailserver.install("example.com")                       # a second install does not take our files for originals
    mailserver.uninstall()
    assert not main.exists() and master.read_text() == "# the distribution's own\n"


def test_a_change_of_the_owner_between_two_installs_is_what_uninstall_puts_back(ms):
    main, mailname = system.etc() / "postfix" / "main.cf", system.etc() / "mailname"
    main.parent.mkdir(parents=True, exist_ok=True)
    main.write_text("# A\n")
    mailname.unlink(missing_ok=True)
    mailserver.install("example.com")
    mailserver.uninstall()
    assert main.read_text() == "# A\n" and not mailname.exists()
    main.write_text("# B\n")                               # the owner's own, written after
    mailname.write_text("mx.example.org\n")
    mailserver.install("example.com")
    mailserver.uninstall()
    assert main.read_text() == "# B\n" and mailname.read_text() == "mx.example.org\n"


def test_the_configuration_files_are_replaced_whole_with_their_mode(ms):
    main = system.etc() / "postfix" / "main.cf"
    main.parent.mkdir(parents=True, exist_ok=True)
    main.write_text("# the distribution's own\n")
    main.chmod(0o640)
    seen = main.with_name("seen-by-a-daemon")
    os.link(main, seen)                                     # what a daemon that opened it meanwhile reads
    mailserver.install("example.com")
    assert seen.read_text() == "# the distribution's own\n" and system.OURS in main.read_text()
    assert stat.S_IMODE(main.stat().st_mode) == 0o640 and not list(main.parent.glob(".*.tmp"))


def test_a_file_of_ours_left_behind_is_never_kept_as_the_original(ms):
    main = system.etc() / "postfix" / "main.cf"
    main.parent.mkdir(parents=True, exist_ok=True)
    main.write_text((system.CONF / "main.cf").read_text())  # left by an install whose data folder was lost
    mailserver.install("example.com")
    assert not (store.root() / "backup" / "main.cf").exists()


def test_an_install_cut_in_the_middle_is_not_installed_and_runs_again(ms, monkeypatch):
    cut = {"on": True}
    real_start = system.start

    def start():
        if cut["on"]:
            raise KeyboardInterrupt                       # Harness stopped while the services were starting
        real_start()
    monkeypatch.setattr(system, "start", start)
    monkeypatch.setattr(system, "uninstall", lambda purge=False: None)   # ... too suddenly to clean up
    with pytest.raises(KeyboardInterrupt):
        mailserver.install("example.com")
    st = mailserver.status()
    assert (st["installed"], st["unfinished"], st["unsupported"]) == (False, True, None)
    with pytest.raises(store.MailServerError) as e:
        mailserver.create_mailbox("ann@example.com")
    assert e.value.code == "not_installed"
    cut["on"] = False
    assert mailserver.install("example.com")["installed"]


def test_another_mail_server_is_not_replaced(ms, monkeypatch):
    monkeypatch.setattr(system, "foreign_packages", lambda: ["postfix"])
    with pytest.raises(store.MailServerError) as e:
        mailserver.install("example.com")
    assert e.value.code == "other_mail_server" and not store.installed()
    assert mailserver.install("example.com", replace=True)["installed"]


def test_api(ms, client):
    assert client.get("/api/mailserver").json()["installed"] is False
    assert client.get("/api/mailserver/mailboxes").status_code == 404
    assert client.post("/api/mailserver/install", json={"domain": "not a domain"}).status_code == 400
    st = client.post("/api/mailserver/install", json={"domain": "example.com"}).json()
    assert st["installed"] and st["connection"]["smtp"]["port"] == 587
    box = client.post("/api/mailserver/mailboxes", json={"address": "ann@example.com"}).json()
    assert box["password"] and client.get("/api/mailserver/mailboxes/ann@example.com/password").json()["password"] == box["password"]
    assert [b["address"] for b in client.get("/api/mailserver/mailboxes").json()] == ["ann@example.com"]
    assert "password" not in client.get("/api/mailserver/mailboxes").json()[0]
    assert client.post("/api/mailserver/aliases", json={"source": "hi@example.com", "targets": ["ann@example.com"]}).status_code == 200
    assert "hi@example.com" in [a["source"] for a in client.get("/api/mailserver/aliases").json()]
    assert client.delete("/api/mailserver/aliases/hi@example.com").json() == {"ok": True}
    assert client.put("/api/mailserver/relay", json={"host": "smtp.relay.example"}).status_code in (404, 405)
    assert client.post("/api/mailserver/refresh").json()["needs_refresh"] is False
    assert client.get("/api/mailserver/queue").json() == [] and client.get("/api/mailserver/logs").json() == {"logs": "", "events": []}
    assert client.post("/api/mailserver/domains", json={"name": "example.org"}).json()["name"] == "example.org"
    assert client.delete("/api/mailserver/domains/example.org").json() == {"ok": True}
    assert client.delete("/api/mailserver/mailboxes/ann@example.com?purge=true").json() == {"ok": True}
    client.cookies.clear()
    assert client.get("/api/mailserver").status_code == 401


def test_the_log_is_read_off_the_event_loop(ms, client, monkeypatch):
    import asyncio
    mailserver.install("example.com")
    on_loop = []

    def events(text):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return []
    monkeypatch.setattr(journal, "events", events)
    assert client.get("/api/mailserver/logs").status_code == 200 and on_loop == [False]


def test_cloudflare_records_are_created_and_only_our_own_updated(mx, monkeypatch):
    zone = [{"id": "r1", "type": "MX", "name": "example.com", "content": "mx.elsewhere.example", "priority": 10, "comment": ""},
            {"id": "r2", "type": "TXT", "name": "example.com", "content": "v=spf1 mx ~all", "comment": "ours"}]
    sent = []

    def cf(method, path, headers, body):
        if path.startswith("/zones?") or path == "/zones":
            return 200, {"success": True, "result": [{"id": "z1", "name": "example.com"}], "result_info": {"total_pages": 1}}, "application/json"
        if method == "GET":
            q = dict(p.split("=") for p in path.split("?")[1].split("&"))
            return 200, {"success": True, "result": [r for r in zone if r["name"] == q["name"] and r["type"] == q["type"]]}, "application/json"
        sent.append((method, path.split("/")[-1], json.loads(body)))
        return 200, {"success": True, "result": {}}, "application/json"
    srv = _Server(cf)
    monkeypatch.setenv("MAXXING_CLOUDFLARE_API", srv.url)
    vault.put("CLOUDFLARE_API_TOKEN", "cf-tok")
    records = [{"type": "MX", "name": "example.com", "value": "mail.example.com", "priority": 10},
               {"type": "TXT", "name": "example.com", "value": "v=spf1 mx include:relay.example ~all"},
               {"type": "TXT", "name": "_dmarc.example.com", "value": "v=DMARC1; p=none"},
               {"type": "A", "name": "mail.example.org", "value": "203.0.113.7"}]
    try:
        out = providers.cf_records(records, comment="ours", update_own=True)
        assert providers.cf_zones_of(["example.com", "example.org"]) == {"example.com": "example.com"}
    finally:
        srv.httpd.shutdown()
    assert out["done"] == ["TXT _dmarc.example.com"] and out["updated"] == ["TXT example.com"]
    assert [c["record"] for c in out["conflicts"]] == ["MX example.com", "A mail.example.org"]   # someone else's MX stays
    assert [(m, last) for m, last, _ in sent] == [("PATCH", "r2"), ("POST", "dns_records")]


def test_a_cloudflare_answer_that_is_not_json_does_not_stop_the_next_records(mx, monkeypatch):
    sent = []

    def cf(method, path, headers, body):
        if path.startswith("/zones?") or path == "/zones":
            return 200, {"success": True, "result": [{"id": "z1", "name": "example.com"}], "result_info": {"total_pages": 1}}, "application/json"
        if method == "GET":
            return 200, {"success": True, "result": []}, "application/json"
        sent.append(json.loads(body)["name"])
        if len(sent) == 3:                                        # a proxy error page in the middle
            return 502, b"<html>Bad gateway</html>", "text/html"
        return 200, {"success": True, "result": {}}, "application/json"
    srv = _Server(cf)
    monkeypatch.setenv("MAXXING_CLOUDFLARE_API", srv.url)
    vault.put("CLOUDFLARE_API_TOKEN", "cf-tok")
    records = [{"type": "TXT", "name": f"r{i}.example.com", "value": f"v{i}"} for i in range(4)]
    try:
        out = providers.cf_records(records, comment="ours", update_own=True)
    finally:
        srv.httpd.shutdown()
    assert sent == [r["name"] for r in records]                    # all four tried
    assert out["done"] == ["TXT r0.example.com", "TXT r1.example.com", "TXT r3.example.com"]
    assert [c["record"] for c in out["conflicts"]] == ["TXT r2.example.com"]
    assert "502" in out["conflicts"][0]["why"] and "unreachable" not in out["message"]


def test_our_own_srv_record_is_updated_not_created_twice(mx, monkeypatch):
    zone = [{"id": "s1", "type": "SRV", "name": "_imaps._tcp.example.com", "comment": "ours",
             "data": {"priority": 0, "weight": 1, "port": 993, "target": "old.example.com"}}]
    sent = []

    def cf(method, path, headers, body):
        if path.startswith("/zones?") or path == "/zones":
            return 200, {"success": True, "result": [{"id": "z1", "name": "example.com"}], "result_info": {"total_pages": 1}}, "application/json"
        if method == "GET":
            q = dict(p.split("=") for p in path.split("?")[1].split("&"))
            return 200, {"success": True, "result": [r for r in zone if r["name"] == q["name"] and r["type"] == q["type"]]}, "application/json"
        sent.append((method, path.split("/")[-1]))
        return 200, {"success": True, "result": {}}, "application/json"
    srv = _Server(cf)
    monkeypatch.setenv("MAXXING_CLOUDFLARE_API", srv.url)
    vault.put("CLOUDFLARE_API_TOKEN", "cf-tok")
    try:
        out = providers.cf_records([{"type": "SRV", "name": "_imaps._tcp.example.com", "value": "0 1 993 mail.example.com"}],
                                   comment="ours", update_own=True)
    finally:
        srv.httpd.shutdown()
    assert out["updated"] == ["SRV _imaps._tcp.example.com"] and sent == [("PATCH", "s1")]


def test_removing_a_domain_or_the_server_removes_its_records_on_cloudflare(ms, monkeypatch):
    mailserver.install("example.com")
    mailserver.add_domain("example.org")
    zone = {"z1": [{"id": "a1", "type": "A", "name": "mail.example.com", "content": "203.0.113.7", "comment": mailserver.CF_COMMENT},
                   {"id": "m1", "type": "MX", "name": "example.com", "content": "mail.example.com", "comment": mailserver.CF_COMMENT},
                   {"id": "w1", "type": "A", "name": "www.example.com", "content": "203.0.113.8", "comment": ""}],
            "z2": [{"id": "m2", "type": "MX", "name": "example.org", "content": "mail.example.com", "comment": mailserver.CF_COMMENT},
                   {"id": "d2", "type": "TXT", "name": "mx1._domainkey.example.org", "content": "v=DKIM1", "comment": mailserver.CF_COMMENT},
                   {"id": "o2", "type": "TXT", "name": "example.org", "content": "v=spf1 -all", "comment": "someone else"}]}
    deleted = []

    def cf(method, path, headers, body):
        p = path.split("?")[0]
        if p == "/zones":
            return 200, {"success": True, "result": [{"id": "z1", "name": "example.com"}, {"id": "z2", "name": "example.org"}],
                         "result_info": {"total_pages": 1}}, "application/json"
        z = p.split("/")[2]
        if method == "DELETE":
            deleted.append(p.split("/")[-1])
            return 200, {"success": True, "result": {}}, "application/json"
        return 200, {"success": True, "result": zone[z], "result_info": {"total_pages": 1}}, "application/json"
    srv = _Server(cf)
    monkeypatch.setenv("MAXXING_CLOUDFLARE_API", srv.url)
    vault.put("CLOUDFLARE_API_TOKEN", "cf-tok")
    try:
        out = mailserver.remove_domain("example.org")
        assert deleted == ["m2", "d2"] and out["removed"] == ["MX example.org", "TXT mx1._domainkey.example.org"]
        deleted.clear()
        assert mailserver.uninstall()["errors"] == [] and deleted == ["m1", "a1"]   # never a record of someone else
    finally:
        srv.httpd.shutdown()


def test_removing_a_domain_keeps_the_a_record_of_the_mail_name(ms, monkeypatch):
    mailserver.install("example.com", host="mail.example.org")
    mailserver.add_domain("example.org")
    c = mailserver.CF_COMMENT
    zone = [{"id": "a1", "type": "A", "name": "mail.example.org", "content": "203.0.113.7", "comment": c},
            {"id": "m1", "type": "MX", "name": "example.org", "content": "mail.example.org", "comment": c}]
    deleted = []

    def cf(method, path, headers, body):
        p = path.split("?")[0]
        if p == "/zones":
            return 200, {"success": True, "result": [{"id": "z1", "name": "example.org"}],
                         "result_info": {"total_pages": 1}}, "application/json"
        if method == "DELETE":
            deleted.append(p.split("/")[-1])
            return 200, {"success": True, "result": {}}, "application/json"
        return 200, {"success": True, "result": zone, "result_info": {"total_pages": 1}}, "application/json"
    srv = _Server(cf)
    monkeypatch.setenv("MAXXING_CLOUDFLARE_API", srv.url)
    vault.put("CLOUDFLARE_API_TOKEN", "cf-tok")
    try:
        assert mailserver.remove_domain("example.org")["errors"] == [] and deleted == ["m1"]   # the mail still arrives
    finally:
        srv.httpd.shutdown()


def test_removing_the_domain_that_is_the_mail_name_keeps_only_its_a_record(ms, monkeypatch):
    mailserver.install("example.com", host="example.com")
    mailserver.add_domain("example.org")
    c = mailserver.CF_COMMENT
    zone = [{"id": "a1", "type": "A", "name": "example.com", "content": "203.0.113.7", "comment": c},
            {"id": "m1", "type": "MX", "name": "example.com", "content": "example.com", "comment": c},
            {"id": "s1", "type": "TXT", "name": "example.com", "content": "v=spf1 mx ~all", "comment": c},
            {"id": "d1", "type": "TXT", "name": "_dmarc.example.com", "content": "v=DMARC1", "comment": c}]
    deleted = []

    def cf(method, path, headers, body):
        p = path.split("?")[0]
        if p == "/zones":
            return 200, {"success": True, "result": [{"id": "z1", "name": "example.com"}],
                         "result_info": {"total_pages": 1}}, "application/json"
        if method == "DELETE":
            deleted.append(p.split("/")[-1])
            return 200, {"success": True, "result": {}}, "application/json"
        return 200, {"success": True, "result": zone, "result_info": {"total_pages": 1}}, "application/json"
    srv = _Server(cf)
    monkeypatch.setenv("MAXXING_CLOUDFLARE_API", srv.url)
    vault.put("CLOUDFLARE_API_TOKEN", "cf-tok")
    try:
        assert mailserver.remove_domain("example.com")["errors"] == [] and deleted == ["m1", "s1", "d1"]
    finally:
        srv.httpd.shutdown()


def test_removing_a_domain_keeps_the_records_of_a_hosted_subdomain(ms, monkeypatch):
    mailserver.install("example.com")
    mailserver.add_domain("example.org")
    mailserver.add_domain("shop.example.org")
    c = mailserver.CF_COMMENT
    zone = [{"id": "m1", "type": "MX", "name": "example.org", "content": "mail.example.com", "comment": c},
            {"id": "d1", "type": "TXT", "name": "mx1._domainkey.example.org", "content": "v=DKIM1", "comment": c},
            {"id": "m2", "type": "MX", "name": "shop.example.org", "content": "mail.example.com", "comment": c},
            {"id": "d2", "type": "TXT", "name": "mx1._domainkey.shop.example.org", "content": "v=DKIM1", "comment": c},
            {"id": "r2", "type": "TXT", "name": "_dmarc.shop.example.org", "content": "v=DMARC1", "comment": c}]
    deleted = []

    def cf(method, path, headers, body):
        p = path.split("?")[0]
        if p == "/zones":
            return 200, {"success": True, "result": [{"id": "z1", "name": "example.org"}],
                         "result_info": {"total_pages": 1}}, "application/json"
        if method == "DELETE":
            deleted.append(p.split("/")[-1])
            return 200, {"success": True, "result": {}}, "application/json"
        return 200, {"success": True, "result": zone, "result_info": {"total_pages": 1}}, "application/json"
    srv = _Server(cf)
    monkeypatch.setenv("MAXXING_CLOUDFLARE_API", srv.url)
    vault.put("CLOUDFLARE_API_TOKEN", "cf-tok")
    try:
        assert mailserver.remove_domain("shop.example.org")["errors"] == [] and deleted == ["m2", "d2", "r2"]
        mailserver.add_domain("shop.example.org")           # the parent staying does not keep the subdomain's
        deleted.clear()
        assert mailserver.remove_domain("example.org")["errors"] == [] and deleted == ["m1", "d1"]
    finally:
        srv.httpd.shutdown()


LOG = """\
2026-01-02T10:00:00+00:00 box postfix/smtpd[1]: connect from mail.example.net[203.0.113.9]
2026-01-02T10:00:01+00:00 box postfix/qmgr[2]: 3D74D3D79A1: from=<bob@example.net>, size=634, nrcpt=1 (queue active)
2026-01-02T10:00:01+00:00 box postfix/lmtp[3]: 3D74D3D79A1: to=<ann@example.com>, relay=mail.example.com[private/dovecot-lmtp], delay=0.16, dsn=2.0.0, status=sent (250 2.0.0 <ann@example.com> L9 Saved)
2026-01-02T10:05:00+00:00 box postfix/qmgr[2]: 9169C3D79A8: from=<ann@example.com>, size=415, nrcpt=2 (queue active)
2026-01-02T10:05:01+00:00 box postfix/smtp[4]: 9169C3D79A8: to=<bob@example.net>, relay=mx.example.net[203.0.113.9]:25, delay=0.5, dsn=2.0.0, status=sent (250 ok)
2026-01-02T10:05:02+00:00 box postfix/smtp[4]: 9169C3D79A8: to=<zoe@example.org>, relay=none, delay=150, dsn=4.4.1, status=deferred (connect to mx.example.org[198.51.100.7]:25: Connection timed out)
2026-01-02T10:06:00+00:00 box postfix/smtp[4]: AE7363D79AC: to=<nobody@example.test>, relay=none, delay=0.1, dsn=5.4.4, status=bounced (Host or domain name not found)
2026-01-02T10:07:00+00:00 box postfix/smtpd[5]: NOQUEUE: reject: RCPT from unknown[198.51.100.20]: 554 5.7.1 <victim@example.net>: Relay access denied; from=<spam@example.org> to=<victim@example.net> proto=ESMTP helo=<x>
2026-01-02T10:08:00+00:00 box dovecot[6]: imap-login: Login: user=<ann@example.com>
"""


def test_the_log_reads_as_one_line_per_message():
    ev = journal.events(LOG)
    assert [e["kind"] for e in ev] == ["refused", "failed", "waiting", "sent", "received"]      # newest first
    refused, failed, waiting, sent, received = ev
    assert received == {"at": "2026-01-02T10:00:01+00:00", "kind": "received", "from": "bob@example.net", "to": "ann@example.com", "detail": ""}
    assert sent["from"] == "ann@example.com" and sent["to"] == "bob@example.net" and sent["detail"] == "mx.example.net"
    assert waiting["to"] == "zoe@example.org" and "Connection timed out" in waiting["detail"]
    assert failed["from"] == "" and failed["detail"] == "Host or domain name not found"
    assert refused["from"] == "spam@example.org" and refused["detail"] == "Relay access denied (unknown[198.51.100.20])"
    assert journal.last_received(LOG, ["example.com"]) == {"at": "2026-01-02T10:00:01+00:00", "from": "bob@example.net"}
    assert journal.last_received(LOG, ["example.com", "example.net"]) is None      # mail between our own addresses proves nothing
    assert journal.events("") == [] and journal.events("not a log line") == []


def test_why_a_machine_cannot_host_the_mail_server(mx, monkeypatch):
    monkeypatch.setattr(system, "unsupported_reason", lambda: "not_root")
    monkeypatch.setattr(checks, "public_ipv4", lambda: None)
    st = mailserver.status()
    assert st["reason"] == "not_root" and "root" in st["unsupported"] and st["public"] is False
    with pytest.raises(store.MailServerError) as e:
        mailserver.install("example.com")
    assert e.value.code == "unsupported"


def test_a_machine_without_a_public_address_is_told_so(ms, monkeypatch):
    mailserver.install("example.com")
    monkeypatch.setattr(checks, "dns", lambda *a: {k: {"ok": None, "found": ""} for k in ("a", "mx", "spf", "dkim", "dmarc")})
    monkeypatch.setattr(checks, "outbound25", lambda: False)
    monkeypatch.setattr(checks, "public_ipv4", lambda: None)
    monkeypatch.setattr(system, "listening", lambda: {"25": True, "587": False, "993": True})
    monkeypatch.setattr(system, "logs", lambda tail=200: LOG)
    r = mailserver.check()["receiving"]
    assert r["public"] is False and r["ports"]["587"] is False and r["last"]["from"] == "bob@example.net"
    assert mailserver.status()["receiving"] == r                             # kept: looking at the page checks nothing


def test_a_catch_all_never_takes_the_mail_of_a_mailbox(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    store.add_mailbox("bob@example.com", "a-long-password")
    assert "ann@example.com ann@example.com" not in _etc("aliases")     # no catch-all: nothing more
    store.set_alias("@example.com", ["ann@example.com"])
    lines = _etc("aliases").splitlines()
    # Postfix looks the alias map up first: each mailbox needs its own line, or the catch-all gets its mail
    assert "bob@example.com bob@example.com" in lines and "ann@example.com ann@example.com" in lines
    assert lines.index("bob@example.com bob@example.com") < lines.index("@example.com ann@example.com")


def test_an_alias_never_loops_nor_leads_nowhere(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    for src, to, code in (("hi@example.com", ["hi@example.com"], "invalid"), ("hi@example.com", ["nobody@example.com"], "not_found"),
                          ("hi@example.com", ["ann@example.com", "gone@example.com"], "not_found")):
        with pytest.raises(store.MailServerError) as e:
            store.set_alias(src, to)
        assert e.value.code == code, (src, to)
    store.set_alias("a@example.com", ["ann+a@example.com"])
    store.set_alias("b@example.com", ["a@example.com", "out@example.net"])
    with pytest.raises(store.MailServerError) as e:
        store.set_alias("a@example.com", ["b@example.com"])                  # a -> b -> a
    assert e.value.code == "invalid" and "hi@example.com" not in [a["source"] for a in store.list_aliases()]


def test_an_alias_never_reaches_itself_through_an_extension(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    with pytest.raises(store.MailServerError) as e:
        store.set_alias("a@example.com", ["a+x@example.com"])               # a+x@ is a@ for Postfix
    assert e.value.code == "invalid"
    store.set_alias("a@example.com", ["ann@example.com"])
    store.set_alias("b@example.com", ["a+y@example.com"])
    with pytest.raises(store.MailServerError) as e:
        store.set_alias("a@example.com", ["b+x@example.com"])               # a -> b+x -> a+y
    assert e.value.code == "invalid"


def test_a_target_ending_with_a_dot_is_checked_like_the_others(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    store.add_mailbox("bob@example.com", "a-long-password")
    with pytest.raises(store.MailServerError) as e:                        # Postfix drops the dot: it is ours
        store.set_alias("a@example.com", ["ghost@example.com."])
    assert e.value.code == "not_found"
    store.set_alias("a@example.com", ["ann@example.com"])
    store.set_alias("b@example.com", ["a@example.com."])
    assert {a["source"]: a["targets"] for a in store.list_aliases()}["b@example.com"] == ["a@example.com"]
    with pytest.raises(store.MailServerError) as e:
        store.set_alias("a@example.com", ["b@example.com."])                # a -> b -> a
    assert e.value.code == "invalid"
    store.set_alias("x@example.com", ["bob@example.com."])
    store.remove_mailbox("bob@example.com")
    assert "x@example.com" not in [a["source"] for a in store.list_aliases()] and _dangling() == []


def _dangling() -> list[str]:
    """Alias targets on a domain of this server that are neither a mailbox nor an alias (nor their + form)."""
    hosted = {d["name"] for d in store.list_domains()}
    known = {b["address"] for b in store.list_mailboxes()} | {a["source"] for a in store.list_aliases()}
    return [f"{a['source']} -> {t}" for a in store.list_aliases() for t in a["targets"]
            if t.rpartition("@")[2] in hosted and t not in known and store._base(t) not in known]


def test_removing_a_mailbox_or_an_alias_leaves_no_alias_leading_nowhere(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    store.add_mailbox("bob@example.com", "a-long-password")
    store.set_alias("a@example.com", ["ann@example.com"])
    store.set_alias("b@example.com", ["a@example.com"])                    # b -> a -> ann
    store.set_alias("c@example.com", ["ann+news@example.com", "out@example.net"])
    store.set_alias("d@example.com", ["b@example.com", "bob@example.com"])
    store.remove_mailbox("ann@example.com")
    assert _dangling() == []
    aliases = {a["source"]: a["targets"] for a in store.list_aliases()}
    assert "a@example.com" not in aliases and "b@example.com" not in aliases
    assert aliases["c@example.com"] == ["out@example.net"] and aliases["d@example.com"] == ["bob@example.com"]
    assert aliases["postmaster@example.com"] == ["bob@example.com"]
    assert "b@example.com a@example.com" not in _etc("aliases").splitlines() and "ann+news" not in _etc("aliases")
    store.set_alias("e@example.com", ["bob@example.com"])
    store.set_alias("f@example.com", ["e@example.com"])
    store.set_alias("g@example.com", ["e+x@example.com", "bob@example.com"])
    store.remove_alias("e@example.com")
    assert _dangling() == []
    aliases = {a["source"]: a["targets"] for a in store.list_aliases()}
    assert "f@example.com" not in aliases and aliases["g@example.com"] == ["bob@example.com"]


def test_removing_a_domain_leaves_no_alias_of_another_domain_leading_to_it(ms):
    mailserver.install("example.com")
    store.add_domain("other.org")
    store.add_mailbox("bob@example.com", "a-long-password")
    store.set_alias("y@other.org", ["bob@example.com"])
    store.set_alias("x@example.com", ["y@other.org"])
    store.set_alias("z@example.com", ["y+news@other.org", "bob@example.com"])
    store.remove_domain("other.org")
    aliases = {a["source"]: a["targets"] for a in store.list_aliases()}
    assert "x@example.com" not in aliases and aliases["z@example.com"] == ["bob@example.com"]
    assert "other.org" not in _etc("aliases")


def test_a_mailbox_added_while_its_domain_is_removed_keeps_it(ms, monkeypatch):
    mailserver.install("example.com")
    mailserver.add_domain("other.org")
    real = store.domain

    def domain_then_a_mailbox(name):                                   # another tab, between check and delete
        d = real(name)
        if name != "other.org":
            return d
        monkeypatch.setattr(store, "domain", real)
        store.add_mailbox("late@other.org", "a-long-password")
        return d
    monkeypatch.setattr(store, "domain", domain_then_a_mailbox)
    try:
        store.remove_domain("other.org")
    except store.MailServerError as e:
        assert e.code == "in_use"
    domains = {d["name"] for d in store.list_domains()}
    assert all(b["domain"] in domains for b in store.list_mailboxes())


def test_postmaster_and_abuse_cannot_be_removed(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    for src in ("postmaster@example.com", "Abuse@example.com"):
        with pytest.raises(store.MailServerError) as e:
            store.remove_alias(src)
        assert e.value.code == "in_use"
    store.set_alias("abuse@example.com", ["out@example.net"])           # pointed elsewhere: fine
    assert "abuse@example.com out@example.net" in _etc("aliases").splitlines()


def test_postmaster_and_abuse_stay_when_their_mailbox_goes(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    store.add_mailbox("bob@example.com", "a-long-password")
    store.remove_mailbox("ann@example.com")
    lines = _etc("aliases").splitlines()
    assert "postmaster@example.com bob@example.com" in lines and "abuse@example.com bob@example.com" in lines
    store.remove_mailbox("bob@example.com")
    assert not any(x.startswith("postmaster@example.com ") for x in _etc("aliases").splitlines())                       # no mailbox left: nowhere to send it


def test_an_alias_through_postmaster_stays_when_its_mailbox_goes(ms):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    store.add_mailbox("bob@example.com", "a-long-password")
    store.set_alias("support@example.com", ["postmaster@example.com"])
    store.remove_mailbox("ann@example.com")
    aliases = {a["source"]: a["targets"] for a in store.list_aliases()}
    assert aliases["postmaster@example.com"] == ["bob@example.com"]
    assert aliases["support@example.com"] == ["postmaster@example.com"]                 # postmaster@ came back first


def test_the_status_runs_no_program_and_no_schema_twice(ms, monkeypatch):
    mailserver.install("example.com")
    mailserver.add_domain("example.org")
    for f in ("selfsigned.crt", "selfsigned.key"):                      # what openssl writes (dry here)
        (store.root() / "certs" / f).write_text("x")
    ran, sql = [], []
    getattr(system, "_memo", {}).clear()
    monkeypatch.setattr(system, "_sh", lambda *cmd, **k: ran.append(cmd[0]) or (0, "2.3.21 (47349e2482)"))
    real_run, real_connect = store.subprocess.run, store.sqlite3.connect
    monkeypatch.setattr(store.subprocess, "run", lambda cmd, **k: ran.append(" ".join(cmd[:2])) or real_run(cmd, **k))

    def connect(*a, **k):
        c = real_connect(*a, **k)
        c.set_trace_callback(sql.append)
        return c
    monkeypatch.setattr(store.sqlite3, "connect", connect)
    first = mailserver.status()
    ran.clear()
    sql.clear()
    assert mailserver.status() == first and first["versions"]["dovecot"] == "2.3.21"
    assert ran == [], ran
    assert not any("CREATE TABLE" in x or "journal_mode" in x for x in sql)


def test_the_size_of_a_mailbox_is_read_once_a_minute(ms, monkeypatch):
    mailserver.install("example.com")
    new = store.mail_dir() / "example.com" / "ann" / "Maildir" / "new"          # mail kept from an earlier install
    new.mkdir(parents=True)
    (new / "1").write_bytes(b"x" * 2 * 1048576)
    store.add_mailbox("ann@example.com", "a-long-password")
    walks = []
    real = store.os.walk
    monkeypatch.setattr(store.os, "walk", lambda p, *a, **k: walks.append(p) or real(p, *a, **k))
    assert [b["used_mb"] for b in store.list_mailboxes()] == [2.0]
    assert [b["used_mb"] for b in store.list_mailboxes()] == [2.0] and len(walks) <= 1
    monkeypatch.setattr(store, "SIZE_TTL_S", 0)
    (new / "2").write_bytes(b"x" * 1048576)
    assert [b["used_mb"] for b in store.list_mailboxes()] == [3.0]


def test_the_dkim_check_compares_the_key(ms, monkeypatch):
    rec = {"v=DKIM1; k=rsa; p=AAAB CCC": True, "v=DKIM1; k=rsa; p=OTHER": False}
    for txt, ok in rec.items():
        monkeypatch.setattr(checks, "_q", lambda c, name, rtype: [])
        monkeypatch.setattr(checks, "_txt", lambda c, name, txt=txt: [txt] if "_domainkey" in name else [])
        assert checks.dns("example.com", "mail.example.com", None, "mx1", "AAABCCC")["dkim"]["ok"] is ok


def test_the_spf_check_reads_records_as_receivers_do(monkeypatch):
    for spf, ip, ok in (("v=spf1 +mx ~all", "203.0.113.7", True), ("v=spf1 MX -all", None, True),
                        ("v=spf1 ip4:203.0.113.7/32 -all", "203.0.113.7", True),
                        ("v=spf1 ip4:203.0.113.0/24 -all", "203.0.113.7", True),
                        ("v=spf1 a ~all", "203.0.113.7", True),                      # the domain points here too
                        ("v=spf1 A:mail.example.com ~all", None, True), ("v=spf1 mx:example.com ~all", None, True),
                        ("v=spf1 -mx ~all", "203.0.113.7", False), ("v=spf1 ~a:mail.example.com -all", None, False),
                        ("v=spf1 ip4:198.51.100.1 ~all", "203.0.113.7", False),
                        ("v=spf1 ip4:None ~all", None, False), ("v=spf1 a ~all", "198.51.100.1", False),
                        ("v=spf1 -ip4:203.0.113.7 mx ~all", "203.0.113.7", False)):      # the first match decides
        monkeypatch.setattr(checks, "_q", lambda c, name, rtype: ["203.0.113.7"] if rtype == "A" else [])
        monkeypatch.setattr(checks, "_txt", lambda c, name, spf=spf: [spf] if name == "example.com" else [])
        assert checks.dns("example.com", "mail.example.com", ip, "mx1")["spf"]["ok"] is ok, (spf, ip)


def test_infra_finds_the_dkim_key_of_this_mail_server(ms, monkeypatch):
    from maxxing.infra import dnsinfo, mailinfo
    mailserver.install("example.com")
    sel = store.domain("example.com")["selector"]
    monkeypatch.setattr(dnsinfo, "_query", lambda c, name, rtype: [{"type": 16, "data": '"v=DKIM1; k=rsa; p=MIIB"'}]
                        if name == f"{sel}._domainkey.example.com" and rtype == "TXT" else [])
    [h] = mailinfo.domains_health({"example.com": {"expects": True, "sources": ["mail_page"]}}, refresh=True)
    assert h["dkim"] == [sel] and "no_dkim" not in [p["code"] for p in h["problems"]]


def test_infra_advises_the_spf_of_an_extra_domain_of_this_mail_server(ms, monkeypatch):
    from maxxing.infra import dnsinfo, mailinfo
    mailserver.install("example.com")
    mailserver.add_domain("example.org")
    monkeypatch.setattr(dnsinfo, "_query", lambda c, name, rtype: [{"type": 15, "data": "10 mail.example.com."}]
                        if (name, rtype) == ("example.org", "MX") else [])
    [h] = mailinfo.domains_health({"example.org": {"expects": True}}, refresh=True,
                                  smtp_of={"example.org": ["mail.example.com"]})
    [p] = [p for p in h["problems"] if "spf" in p["code"]]
    assert p["code"] == "no_spf" and p["params"]["record"] == "v=spf1 mx a:mail.example.com ~all"


def test_the_dns_of_a_domain_is_asked_at_once(monkeypatch):
    import time as t
    monkeypatch.setattr(checks, "_q", lambda c, name, rtype: t.sleep(0.3) or [])
    monkeypatch.setattr(checks, "_txt", lambda c, name: t.sleep(0.3) or [])
    start = t.monotonic()
    out = checks.dns("example.com", "mail.example.com", "203.0.113.7", "mx1")
    assert t.monotonic() - start < 0.9 and set(out) == {"a", "mx", "spf", "dkim", "dmarc"}    # not 5 x 0.3 s


def test_the_ports_and_the_log_are_read_while_dns_answers(ms, monkeypatch):
    import threading
    mailserver.install("example.com")
    asked, seen = threading.Event(), []
    monkeypatch.setattr(system, "listening", lambda: asked.set() or {"25": True, "587": True, "993": True})
    monkeypatch.setattr(checks, "dns", lambda *a, **k: seen.append(asked.wait(3)) or _ok_dns())
    mailserver.check()
    assert seen == [True]


def test_the_zone_file_cuts_long_txt_records(ms):
    from maxxing import cmd_mailserver
    mailserver.install("example.com")
    lines = cmd_mailserver.zone(store.dns("example.com", "203.0.113.7")).splitlines()
    dkim = next(x for x in lines if "_domainkey" in x)
    parts = dkim.split("\t")[-1].split('" "')
    assert len(parts) > 1 and all(len(p.strip('"')) <= 255 for p in parts)


def test_a_password_not_on_the_email_page_is_printed_once(ms, capsys, monkeypatch):
    from maxxing import cli, cmd_mailserver  # noqa: F401
    mailserver.install("example.com")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert cli.main(["mailserver", "box", "add", "zoe@example.com", "--no-page"]) == 0
    assert "password: " in capsys.readouterr().out                      # else nobody would ever know it
    assert cli.main(["mailserver", "box", "password", "zoe@example.com"]) == 0
    assert "new password for zoe@example.com: " in capsys.readouterr().out


def test_a_page_account_of_the_same_address_elsewhere_is_left_alone(ms):
    mailserver.install("example.com")
    other = {"address": "ann@example.com", "username": "ann@example.com", "imap_host": "imap.gmail.com",
             "imap_port": 993, "imap_tls": "ssl", "smtp_host": "smtp.gmail.com", "smtp_port": 587, "smtp_tls": "starttls"}
    acc = mail.add_account(other, "gmail-password", skip_test=True)[0]
    mailserver.create_mailbox("ann@example.com", password="a-long-password")
    assert vault.get(mail.password_key(acc["id"])) == "gmail-password"
    mailserver.set_password("ann@example.com", "another-long-password")
    mailserver.delete_mailbox("ann@example.com")
    mailserver.uninstall()
    assert vault.get(mail.password_key(acc["id"])) == "gmail-password"
    assert [a["id"] for a in mail.list_accounts()] == [acc["id"]]


def test_uninstall_closes_the_ports_it_opened_and_starts_the_old_server_again(ms, monkeypatch):
    mailserver.install("example.com")
    calls = []

    def sh(*cmd, **kw):
        calls.append(" ".join(cmd))
        if cmd[:2] == ("ufw", "status"):
            return 0, "Status: active\n\nTo   Action  From\n25/tcp   ALLOW   Anywhere\n"   # 25 was the owner's
        if cmd[:2] == ("systemctl", "is-enabled"):
            return 0, "enabled" if cmd[2] == "postfix" else "disabled"
        if cmd[:2] == ("systemctl", "is-active"):
            return 0, "active" if cmd[2] in ("postfix", "dovecot") else "inactive"
        return 0, ""
    monkeypatch.setattr(system, "_sh", sh)
    monkeypatch.setattr(system, "dry", lambda: False)
    monkeypatch.setattr(system.shutil, "which", lambda *a, **k: "/usr/sbin/ufw")
    assert system.open_firewall()
    assert "ufw allow 587/tcp comment Harness Maxxing mail server" in calls and not any("allow 25/" in c for c in calls)
    system.remember_services()                       # --replace: postfix was someone else's, and enabled
    calls.clear()
    monkeypatch.setattr(system, "config_files", dict)
    monkeypatch.setattr(system, "dry", lambda: True)  # the units of /etc/systemd stay out of reach
    system.uninstall()
    assert "ufw delete allow 587/tcp" in calls and "ufw delete allow 993/tcp" in calls
    assert not any("delete allow 25/" in c for c in calls) and "systemctl enable --now postfix" in calls
    assert "systemctl start dovecot" in calls and not any("opendkim" in c and "disable" not in c for c in calls)


def test_a_mailbox_name_has_no_plus(ms):
    mailserver.install("example.com")
    with pytest.raises(store.MailServerError) as e:
        store.add_mailbox("ann+news@example.com", "a-long-password")   # Dovecot would deliver it to ann@
    assert e.value.code == "invalid"
    store.add_mailbox("ann@example.com", "a-long-password")
    store.set_alias("ann+shop@example.com", ["ann@example.com"])        # an alias may have one


def test_the_notices_of_the_server_reach_a_person(ms):
    mailserver.install("example.com")
    lines = _etc("aliases").splitlines()
    assert "postmaster@mail.example.com postmaster@example.com" in lines and "root@mail.example.com postmaster@example.com" in lines


def test_behind_a_cloud_address_translation_the_public_address_is_found(monkeypatch):
    class Sock:
        def __init__(self, *a): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def connect(self, a): pass
        def getsockname(self): return ("172.31.5.9", 4000)
    monkeypatch.setattr(checks.socket, "socket", Sock)
    monkeypatch.setattr(checks, "_egress", {})
    monkeypatch.setattr(checks.httpx, "get", lambda *a, **k: type("R", (), {"text": "fl=1\nip=93.184.216.34\nts=1\n"})())
    assert checks.public_ipv4() == "93.184.216.34"


def test_refresh_waits_for_a_change_of_the_maps(ms, monkeypatch):
    import threading
    mailserver.install("example.com")
    inside, order = threading.Event(), []
    real = system.link_cert

    def slow(host):
        order.append("refresh")
        inside.set()
        import time
        time.sleep(0.3)
        order.append("refresh done")
        return real(host)
    monkeypatch.setattr(system, "link_cert", slow)
    t = threading.Thread(target=mailserver.refresh)
    t.start()
    inside.wait(5)
    store.apply(reload=False)                                            # waits for refresh() to finish
    order.append("apply")
    t.join()
    assert order == ["refresh", "refresh done", "apply"]


def _ok_dns(*a, **k):
    return {k: {"ok": True, "found": ""} for k in ("a", "mx", "spf", "dkim", "dmarc")}


def test_two_checks_at_the_same_time_keep_both_answers(ms, monkeypatch):
    import threading
    mailserver.install("example.com")
    mailserver.add_domain("example.org")

    def dns(domain, *a, **k):
        if domain == "example.com":                 # meanwhile another tab checks the other domain
            t = threading.Thread(target=mailserver.check, args=("example.org",))
            t.start()
            t.join()
        return _ok_dns()
    monkeypatch.setattr(checks, "dns", dns)
    st = mailserver.check("example.com")
    assert all(d["checked"] for d in st["domains"])


def test_a_new_domain_never_drops_a_check_made_meanwhile(ms, monkeypatch):
    import threading
    mailserver.install("example.com")
    monkeypatch.setattr(checks, "dns", _ok_dns)
    seen = []

    def zones(names):
        if names == ["example.org"] and not seen:     # the Cloudflare question of add_domain takes a moment
            seen.append(1)
            t = threading.Thread(target=mailserver.check, args=("example.com",))
            t.start()
            t.join()
        return {n: n for n in names}
    monkeypatch.setattr(providers, "cf_zones_of", zones)
    mailserver.add_domain("example.org")
    doms = {d["name"]: d for d in mailserver.status()["domains"]}
    assert doms["example.com"]["checked"] and doms["example.org"]["cloudflare"] is True


def _meanwhile(monkeypatch, marker: str, other) -> list:
    """Run other() in a thread right when a statement containing marker starts (it may have to wait for it)."""
    import threading
    real, threads = store.db, []

    def db():
        c = real()

        def trace(sql):
            if marker in sql and not threads:
                t = threading.Thread(target=other)
                threads.append(t)
                t.start()
                t.join(0.5)
        c.set_trace_callback(trace)
        return c
    monkeypatch.setattr(store, "db", db)
    return threads


def test_a_mailbox_and_an_alias_of_one_address_are_never_both_made(ms, monkeypatch):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    errors = []

    def alias():
        try:
            store.set_alias("bob@example.com", ["ann@example.com"])
        except store.MailServerError as e:
            errors.append(e.code)
    threads = _meanwhile(monkeypatch, "INSERT INTO mailboxes", alias)
    store.add_mailbox("bob@example.com", "a-long-password")
    threads[0].join()
    assert errors == ["exists"] and "bob@example.com" not in [a["source"] for a in store.list_aliases()]


def test_the_same_mailbox_twice_at_once_is_a_conflict(ms, monkeypatch):
    mailserver.install("example.com")
    got = []

    def add():
        try:
            store.add_mailbox("bob@example.com", "a-long-password")
            got.append("ok")
        except store.MailServerError as e:
            got.append(e.code)
    threads = _meanwhile(monkeypatch, "INSERT INTO mailboxes", add)
    add()
    threads[0].join()
    assert sorted(got) == ["exists", "ok"]


def test_changes_at_the_same_time_never_break_the_maps(ms):
    from concurrent.futures import ThreadPoolExecutor
    mailserver.install("example.com")
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda i: store.set_alias(f"a{i}@example.com", ["x@example.net"]), range(24)))
    assert sum(1 for x in _etc("aliases").splitlines() if x.startswith("a") and "@example.com x@" in x) == 24
    assert not list(store.etc().glob("*.tmp"))


def test_a_message_given_up_after_days_is_failed_in_the_log():
    log = ("2026-01-07T10:00:00+00:00 mx postfix/qmgr[9]: 4A1B2C3D4E: from=<ann@example.com>, status=expired, "
           "returned to sender\n")
    assert journal.events(log) == [{"at": "2026-01-07T10:00:00+00:00", "kind": "failed", "from": "ann@example.com",
                                    "to": "", "detail": "expired, returned to sender"}]


def test_dovecot_finds_one_maildir_whatever_the_case_of_the_address():
    for name, line in (("dovecot-2.3.conf", "auth_username_format = %Lu"), ("dovecot-2.4.conf", "auth_username_format = %{user | lower}")):
        assert line in (system.CONF / name).read_text().splitlines(), name     # top level: %d/%n, %{user} lowercase too


def test_each_mailbox_has_a_quota_dovecot_enforces(ms, monkeypatch):
    mailserver.install("example.com")
    store.add_mailbox("ann@example.com", "a-long-password")
    with store.db() as c:
        c.execute("UPDATE mailboxes SET quota_mb=500 WHERE address='ann@example.com'")
    store.add_mailbox("bob@example.com", "a-long-password")
    lines = dict(x.split(":", 1) for x in _etc("passwd").splitlines())
    assert lines["ann@example.com"].endswith("::userdb_quota_rule=*:storage=500M")
    assert lines["bob@example.com"].endswith(f"::userdb_quota_rule=*:storage={store.DEFAULT_QUOTA_MB}M")
    monkeypatch.setattr(system, "dovecot_version", lambda: (2, 4))
    store.apply(reload=False)
    assert _etc("passwd").splitlines()[0].endswith("::userdb_quota_storage_size=500M")
    c23, c24 = ((system.CONF / f"dovecot-{v}.conf").read_text() for v in ("2.3", "2.4"))
    assert "mail_plugins = $mail_plugins quota" in c23 and "quota = count:User quota" in c23 and "imap_quota" in c23
    assert "quota = yes" in c24 and "imap_quota = yes" in c24 and "\nquota_storage_size = 10G" in c24


def test_mail_apps_that_say_a_short_name_may_send():
    sub = (system.CONF / "master.cf").read_text().split("submission inet")[1].split("\npickup")[0]
    assert "-o smtpd_helo_restrictions=\n" in sub          # Outlook says EHLO DESKTOP-AB12C: not a reason to refuse


def test_exim_or_sendmail_is_never_taken_over(ms, monkeypatch):
    monkeypatch.setattr(system, "foreign_packages", lambda: ["exim4-daemon-light"])
    with pytest.raises(store.MailServerError) as e:
        mailserver.install("example.com", replace=True)    # Postfix would remove it, and uninstall could not bring it back
    assert e.value.code == "other_mail_server" and not store.installed()


def test_the_configuration_is_written_again_when_harness_or_dovecot_changes(ms, monkeypatch):
    mailserver.install("example.com")
    main = system.etc() / "postfix" / "main.cf"
    main.write_text("# an old version\n")
    assert mailserver.refresh()["rewritten"] is False and main.read_text() == "# an old version\n"
    monkeypatch.setattr(system, "dovecot_version", lambda: (2, 4))   # a release upgrade brought Dovecot 2.4
    restarts = []
    monkeypatch.setattr(system, "start", lambda: restarts.append(1))
    st = mailserver.status()                                         # the page only says so: it asks every 30 s
    assert st["needs_refresh"] is True and main.read_text() == "# an old version\n" and not restarts
    assert mailserver.refresh()["rewritten"] is True and restarts == [1]
    assert mailserver.status()["needs_refresh"] is False and "myhostname = mail.example.com" in main.read_text()
    assert "dovecot_config_version" in (system.etc() / "dovecot" / "dovecot.conf").read_text()
    assert mailserver.refresh()["rewritten"] is False


def test_the_old_mail_server_is_still_known_after_a_purge(ms, monkeypatch):
    mailserver.install("example.com")
    system._was_on().parent.mkdir(parents=True, exist_ok=True)
    system._was_on().write_text('["postfix"]')
    mailserver.uninstall(purge=True)
    assert system._was_on().read_text() == '["postfix"]' and not store.installed()


@pytest.mark.parametrize("bad", ["ann\n@example.com", "ann@example.com\nx", "ann@example.co\n.uk"])
def test_addresses_with_a_line_break_are_refused(bad):
    with pytest.raises(store.MailServerError):
        store.clean_address(bad)


def test_a_domain_with_a_trailing_line_break_inside_is_refused():
    with pytest.raises(store.MailServerError):
        store.clean_domain("example.com\n.")
    with pytest.raises(store.MailServerError):
        store.clean_email("ann\n@example.com")


def test_a_remote_answer_saying_reject_is_a_delivery_that_waits():
    line = ("2026-01-02T10:08:00+00:00 box postfix/smtp[6]: 4AB12C3D4E: to=<zoe@example.org>, relay=mx.example.org"
            "[192.0.2.9]:25, delay=1, status=deferred (host mx.example.org said: 450 4.7.1 reject: try later)")
    assert [e["kind"] for e in journal.events(line)] == ["waiting"]


def test_the_log_command_shows_as_many_events_as_tail_asks(mx, monkeypatch, capsys):
    from maxxing import cli, cmd_mailserver  # noqa: F401
    line = ("2026-01-02T10:00:{s:02d}+00:00 box postfix/smtp[6]: 4AB12C3D{k:02X}: to=<zoe@example.org>, relay=mx.example.org"
            "[192.0.2.9]:25, delay=1, status=sent (250 ok)")
    text = "\n".join(line.format(s=k % 60, k=k) for k in range(250))
    monkeypatch.setattr(system, "logs", lambda tail=200: text)
    assert cli.main(["mailserver", "logs", "--tail", "1000"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 250


def test_every_mailserver_command_says_json_when_asked(ms, capsys):
    from maxxing import cli, cmd_mailserver  # noqa: F401
    mailserver.install("example.com")
    mailserver.create_mailbox("ann@example.com", "Ann", "a-long-password-1", False)
    capsys.readouterr()
    for argv in (["alias", "set", "sales@example.com", "ann@example.com"], ["alias", "remove", "sales@example.com"],
                 ["box", "remove", "ann@example.com"], ["logs"], ["uninstall", "--yes"]):
        assert cli.main(["mailserver", *argv, "--json"]) == 0, argv
        json.loads(capsys.readouterr().out)


def test_a_domain_with_a_final_dot_is_the_same_domain_for_the_dns_command(ms, capsys):
    from maxxing import cli, cmd_mailserver  # noqa: F401
    assert cli.main(["mailserver", "install", "example.com."]) == 0
    assert "mailserver dns example.com [--publish]" in capsys.readouterr().out
    assert cli.main(["mailserver", "dns", "example.com.", "--json"]) == 0


def test_exim_installed_after_an_uninstall_is_still_seen(mx, monkeypatch):
    system.claim()                                          # Harness installed the mail packages once
    monkeypatch.setattr(system, "dry", lambda: False)
    monkeypatch.setattr(system, "_sh", lambda *cmd, **kw: (0, "install ok installed") if cmd[-1] in (
        "exim4-daemon-light", "postfix") else (1, ""))
    assert system.foreign_packages() == ["exim4-daemon-light"]


def test_uninstall_leaves_stopped_a_service_that_was_neither_enabled_nor_running(ms, monkeypatch):
    mailserver.install("example.com")
    calls = []

    def sh(*cmd, **kw):
        calls.append(" ".join(cmd))
        return 0, "disabled" if cmd[1:2] == ("is-enabled",) else "inactive"
    monkeypatch.setattr(system, "_sh", sh)
    monkeypatch.setattr(system, "dry", lambda: False)
    system.remember_services()
    calls.clear()
    monkeypatch.setattr(system, "config_files", dict)
    monkeypatch.setattr(system, "dry", lambda: True)
    system.uninstall()
    assert not any(c.startswith(("systemctl enable", "systemctl start")) for c in calls)


def test_a_failed_restart_reload_or_postconf_is_an_error(mx, monkeypatch):
    monkeypatch.setattr(system, "_sh", lambda *cmd, **kw: (1, "Job failed"))
    monkeypatch.setattr(system, "dry", lambda: False)
    for call in (lambda: system.restart("opendkim"), lambda: system.reload("postfix"),
                 lambda: system.set_postfix({"relayhost": ""})):
        with pytest.raises(store.MailServerError):
            call()


def test_a_purge_that_leaves_data_says_so(ms, monkeypatch, capsys):
    from maxxing import cli, cmd_mailserver  # noqa: F401
    mailserver.install("example.com")
    assert cli.main(["mailserver", "uninstall", "--yes", "--purge"]) == 0
    assert "and its data deleted" in capsys.readouterr().out and system.purge_left() == []
    mailserver.install("example.com")
    (store.mail_dir() / "ann" / "cur").mkdir(parents=True, exist_ok=True)
    (store.mail_dir() / "ann" / "cur" / "1.eml").write_text("mail")

    def stuck(path, ignore_errors=False, **kw):                  # a folder on another disk: nothing goes
        pass
    monkeypatch.setattr(system.shutil, "rmtree", stuck)
    assert cli.main(["mailserver", "uninstall", "--yes", "--purge"]) == 1
    out = capsys.readouterr()
    assert "not all deleted" in out.out and str(store.root()) in out.err


def test_the_certificate_links_are_made_one_at_a_time(ms):
    import threading
    mailserver.install("example.com")
    errors = []

    def loop():
        for _ in range(30):
            try:
                system.link_cert("mail.example.com")
            except Exception as e:  # noqa: BLE001
                errors.append(e)
    ts = [threading.Thread(target=loop) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    assert not list((store.root() / "certs").glob("*.new")) and not list((store.root() / "certs").glob(".*.new"))
