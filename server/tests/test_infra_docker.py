"""Docker apps (infra/docker.py): the compose rules, the recipe with a fake docker binary, the page of an app."""
import json
import stat

import pytest

from _org_helpers import client, org  # noqa: F401
from maxxing import config, extensions, vault
from maxxing.infra import build, caddy, docker, registry
from maxxing.infra.actions import ActionError

GOOD = """
services:
  web:
    image: louislam/uptime-kuma:1.23.16
    ports: ["3001:3001"]
    volumes: ["./data/kuma:/app/data"]
"""


def test_rules_rewrite_ports_and_add_limits():
    doc, notes = docker.validate(GOOD)
    web = doc["services"]["web"]
    assert web["ports"] == ["127.0.0.1:3001:3001"]
    assert web["mem_limit"] == docker.DEFAULT_MEM and web["restart"] == "unless-stopped"
    assert any("127.0.0.1" in n for n in notes)
    doc, _ = docker.validate("services:\n  a:\n    image: x/y:1.2\n    mem_limit: 1g\n    restart: always\n"
                             "    ports: ['0.0.0.0:80:80/tcp', '[::]:81:81', '127.0.0.1:82:82',"
                             " {target: 83, published: 8083}]\n")
    a = doc["services"]["a"]
    assert a["ports"][:3] == ["127.0.0.1:80:80/tcp", "127.0.0.1:81:81", "127.0.0.1:82:82"]
    assert a["ports"][3]["host_ip"] == "127.0.0.1" and a["mem_limit"] == "1g" and a["restart"] == "always"
    assert docker.published_ports(doc) == [80, 81, 82, 8083]


@pytest.mark.parametrize("bad,why", [
    ("services:\n  a:\n    image: x/y:latest\n", "not pinned"),
    ("services:\n  a:\n    image: x/y\n", "not pinned"),
    ("services:\n  a:\n    build: .\n    image: x/y:1\n", "build"),
    ("services:\n  a:\n    image: x/y:1\n    network_mode: host\n", "network_mode"),
    ("services:\n  a:\n    image: x/y:1\n    privileged: true\n", "privileged"),
    ("services:\n  a:\n    image: x/y:1\n    pid: host\n", "pid"),
    ("services:\n  a:\n    image: x/y:1\n    cap_add: [SYS_ADMIN]\n", "SYS_ADMIN"),
    ("services:\n  a:\n    image: x/y:1\n    devices: ['/dev/sda:/dev/sda']\n", "devices"),
    ("services:\n  a:\n    image: x/y:1\n    security_opt: ['seccomp:unconfined']\n", "unconfined"),
    ("services:\n  a:\n    image: x/y:1\n    volumes: ['/var/run/docker.sock:/var/run/docker.sock']\n", "socket"),
    ("services:\n  a:\n    image: x/y:1\n    volumes: ['/root:/x']\n", "/root"),
    ("services:\n  a:\n    image: x/y:1\n    volumes: ['db:/var/lib/x']\nvolumes:\n  db: {}\n", "named volume"),
    ("services:\n  a:\n    image: x/y:1\n    volumes: ['../other:/x']\n", "leaves"),
    ("services:\n  a:\n    image: x/y:1\n    ports: ['80']\n", "no host port"),
    ("services:\n  a:\n    image: x/y:1\n    ports: ['${P}:80']\n", "variable"),
    ("services:\n  a:\n    image: x/y:1\n    env_file: /etc/secrets\n", "env_file"),
    ("services:\n  a:\n    image: x/y:1\n    configs: [c]\nconfigs:\n  c: {file: /etc/shadow}\n", "configs c"),
    ("services:\n  a:\n    image: x/y:1\n    secrets: [k]\nsecrets:\n  k: {file: ../../root/.ssh/id_rsa}\n", "secrets k"),
    ("services:\n  a:\n    image: x/y:1\n    networks: [hn]\nnetworks:\n  hn: {external: true, name: host}\n", "host network"),
    ("services:\n  a:\n    image: x/y:1\n    networks: [host]\nnetworks:\n  host: {external: true}\n", "host network"),
    ("services:\n  a:\n    image: x/y:1\n    device_cgroup_rules: ['b *:* rwm']\n", "device_cgroup_rules"),
    ("services:\n  a:\n    image: x/y:1\n    volumes_from: ['container:other']\n", "volumes_from"),
    ("services:\n  a:\n    image: x/y:1\n    cgroup_parent: /\n", "cgroup_parent"),
    ("services:\n  a:\n    image: x/y:1\n    gpus: all\n", "gpus"),
    ("services:\n  a:\n    image: x/y:1\n    volumes: ['./$X:/host']\n", "variable"),
    ("services:\n  a:\n    image: x/y:1\n    volumes: [{type: bind, source: ./data/$X, target: /x}]\n", "variable"),
    ("services:\n  a:\n    image: x/y:1\n    ports: ['127.0.0.1:$P:80']\n", "variable"),
    ("services:\n  a:\n    image: x/y:1\n    ports: [{target: 80, published: $P}]\n", "variable"),
    ("services:\n  a:\n    image: nginx:$T\n", "not pinned"),
    ("services:\n  a:\n    image: x/y:1\n    env_file: ./$E\n", "env_file"),
    ("services:\n  a:\n    image: x/y:1\n    configs: [c]\nconfigs:\n  c: {file: ./$F}\n", "configs c"),
    ("not: [compose\n", "YAML"),
    ("services: {}\n", "no services"),
])
def test_rules_refuse(bad, why):
    with pytest.raises(ActionError) as e:
        docker.validate(bad)
    assert e.value.code == "invalid_compose" and why in str(e.value)


def test_rules_allow_what_is_safe():
    docker.validate("services:\n  a:\n    image: x/y@sha256:" + "a" * 64 + "\n"
                    "    volumes: ['/etc/localtime:/etc/localtime:ro', './data/a:/a', {type: tmpfs, target: /tmp}]\n")
    docker.validate("services:\n  a:\n    image: x/y:1\n    volumes: ['/var/run/docker.sock:/s:ro']\n", allow_socket=True)
    docker.validate("services:\n  a:\n    image: x/y:1\n    configs: [c]\n    secrets: [k]\n"
                    "configs:\n  c: {file: ./conf/app.ini}\nsecrets:\n  k: {environment: TOKEN}\n")
    docker.validate("services:\n  a:\n    image: x/y:1\n    networks: [back]\nnetworks:\n  back: {}\n")
    docker.validate("services:\n  a:\n    image: x/y:1\n    volumes: ['./data/a$$b:/a']\n")


@pytest.fixture
def fake_docker(org, tmp_path, monkeypatch):
    """A docker binary that records its calls; `compose ps` answers one running container."""
    log = tmp_path / "docker.log"
    b = tmp_path / "docker"
    b.write_text("#!/bin/sh\necho \"$*\" >> " + str(log) + "\n"
                 "case \"$*\" in\n"
                 "  version*) echo 27.3.1;;\n"
                 "  'compose version'*) echo 2.29.7;;\n"
                 "  *' ps -a --format json') echo '{\"Service\":\"web\",\"Name\":\"kuma-web-1\",\"State\":\"running\"}';;\n"
                 "  *' logs '*) echo 'web-1 | listening';;\n"
                 "esac\nexit 0\n")
    b.chmod(b.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("MAXXING_DOCKER_BIN", str(b))
    monkeypatch.setattr(docker, "_wait_port", lambda port, s: True)
    monkeypatch.setattr(docker, "_port_busy", lambda port: False)
    return log


@pytest.fixture
def fake_caddy(tmp_path, monkeypatch):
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
    config.update_config(public_url="https://ui.example.com")
    return d


def test_app_add_page_remove(fake_docker, fake_caddy):
    res = docker.app_add("kuma", GOOD, host="kuma.example.com", project="acme", env={"TZ": "UTC"}, secrets_=["ADMIN_PASSWORD"])
    d = docker.apps_dir() / "kuma"
    assert res["url"] == "https://kuma.example.com/" and res["port"] == 3001
    assert "127.0.0.1:3001:3001" in (d / "compose.yaml").read_text()
    env = (d / ".env").read_text()
    assert "TZ=UTC" in env and (d / ".env").stat().st_mode & 0o777 == 0o600
    assert vault.get("APP_KUMA_ADMIN_PASSWORD") in env
    assert "compose -p kuma" in fake_docker.read_text() and "up -d" in fake_docker.read_text()
    reg = registry.resources()["app:local:kuma"]
    assert reg["kind"] == "app" and reg["project"] == "acme" and reg["recipe"]["port"] == 3001
    site = (fake_caddy / "sites" / "kuma.caddy").read_text()
    assert "kuma.example.com {" in site and "reverse_proxy 127.0.0.1:3001" in site

    with pytest.raises(ActionError) as e:
        docker.app_add("kuma", GOOD)
    assert e.value.code == "exists"
    assert docker.app_status("kuma")["containers"][0]["state"] == "running"
    assert "listening" in docker.app_logs("kuma")

    p = docker.page_create("kuma")
    ext = extensions.root() / "app-kuma"
    assert p["route"] == "/x/app-kuma" and json.loads((ext / "manifest.json").read_text())["type"] == "page"
    assert "https://kuma.example.com/" in (ext / "page.js").read_text() and not p["notes"]
    site = (fake_caddy / "sites" / "kuma.caddy").read_text()
    assert "-X-Frame-Options" in site and "frame-ancestors 'self' https://ui.example.com" in site
    caddy.set_frame_parent("kuma", "https://ui.example.com")           # twice: one block only
    assert (fake_caddy / "sites" / "kuma.caddy").read_text().count("frame-parent") == 1
    assert registry.resources()["app:local:kuma"]["recipe"]["page"] == "app-kuma"
    docker.page_remove("kuma")
    assert not ext.exists() and "X-Frame-Options" not in (fake_caddy / "sites" / "kuma.caddy").read_text()

    out = docker.app_remove("kuma")
    assert out["data_kept"] == str(d) and d.exists() and "app:local:kuma" not in registry.resources()
    assert not (fake_caddy / "sites" / "kuma.caddy").exists()
    docker.app_remove("kuma", purge=True)
    assert not d.exists() and vault.get("APP_KUMA_ADMIN_PASSWORD") is None


def test_app_add_refuses_before_creating_anything(fake_docker, fake_caddy):
    with pytest.raises(ActionError) as e:
        docker.app_add("Bad Name", GOOD)
    assert e.value.code == "invalid_name"
    with pytest.raises(ActionError) as e:
        docker.app_add("kuma", GOOD, host="kuma.example.com", port=9999)
    assert e.value.code == "no_port"
    with pytest.raises(ActionError):
        docker.app_add("kuma", "services:\n  a:\n    image: x:latest\n")
    assert not (docker.apps_dir() / "kuma").exists()


def test_app_add_cleans_up_when_docker_fails(fake_docker, fake_caddy, tmp_path):
    b = tmp_path / "docker"
    b.write_text(b.read_text().replace("esac\nexit 0", "  *' up -d'*) echo 'Error: pull access denied' >&2; exit 1;;\nesac\nexit 0"))
    with pytest.raises(ActionError) as e:
        docker.app_add("kuma", GOOD, secrets_=["KEY"])
    assert e.value.code == "start_failed" and "pull access denied" in str(e.value)
    assert not (docker.apps_dir() / "kuma").exists() and vault.get("APP_KUMA_KEY") is None


def test_containers_become_docker_resources():
    probes = {"local": {"server": {}, "containers": [
        {"id": "a1", "name": "kuma-web-1", "image": "louislam/uptime-kuma:1.23.16", "state": "running", "status": "Up 2 hours",
         "ports": [{"host": 3001, "container": 3001}], "compose_project": "kuma", "compose_dir": "/srv/apps/kuma", "service": "web"},
        {"id": "b1", "name": "umami-db-1", "image": "postgres:16", "state": "exited", "status": "Exited (0)",
         "ports": [], "compose_project": "umami", "compose_dir": "/srv/apps/umami"},
        {"id": "b2", "name": "umami-web-1", "image": "umami:2", "state": "running", "status": "Up", "ports": [],
         "compose_project": "umami", "compose_dir": "/srv/apps/umami"},
        {"id": "c1", "name": "lonely", "image": "redis:7", "state": "exited", "status": "Exited (1)", "ports": []}],
        "sites": [{"host": "kuma.example.com", "upstreams": ["127.0.0.1:3001"]}]}}
    res = {r["id"]: r for r in build.build(probes, [], None, None, {}, {}, "/ws", "ui.example.com")}
    kuma, umami, lonely = res["app:local:kuma"], res["app:local:umami"], res["app:local:lonely"]
    assert kuma["kind"] == "app" and kuma["status"] == "ok" and len(kuma["details"]["containers"]) == 1
    assert umami["status"] == "warn" and umami["status_detail"] == "partly_running"
    assert lonely["status"] == "down" and lonely["status_detail"] == "stopped"
    assert "site:local:kuma.example.com" in kuma["links"] and "app:local:kuma" in res["site:local:kuma.example.com"]["links"]


@pytest.fixture
def kuma_app(fake_docker, client, tmp_path, monkeypatch):
    """An app folder `kuma` (no caddy, no page) served by the fake docker; returns the API client."""
    config.update_config(infra_page=True)
    d = tmp_path / "apps" / "kuma"
    d.mkdir(parents=True)
    (d / "compose.yaml").write_text("services: {}\n")
    (d / ".env").write_text("")
    (d / docker.META).write_text(json.dumps({"name": "kuma", "url": None}))
    monkeypatch.setenv("MAXXING_APPS_DIR", str(tmp_path / "apps"))
    return client


def test_docker_not_executable_is_a_readable_error(kuma_app, tmp_path):
    (tmp_path / "docker").chmod(0o644)  # no execute bit for anyone, root included
    r = kuma_app.get("/api/infra/apps/kuma/logs", params={"tail": 5})
    assert r.status_code == 422 and "Permission denied" in r.text
    s = kuma_app.get("/api/infra/apps/kuma")
    assert s.status_code == 200 and "Permission denied" in s.json()["error"]
    assert kuma_app.post("/api/infra/apps/kuma/restart").status_code == 422


def test_missing_app_folder_is_not_reported_as_docker_absent(fake_docker, tmp_path):
    code, _, err = docker._docker("ps", cwd=tmp_path / "gone")
    assert code == 127 and "folder not found" in err and "not installed" not in err


def test_logs_are_capped_and_keep_the_end(kuma_app, tmp_path):
    big = 40 << 20  # one 40 MiB line, then the newest one
    (tmp_path / "docker").write_text("#!/bin/sh\ncase \"$*\" in\n"
                                     f"  *' logs '*) head -c {big} /dev/zero | tr '\\0' 'x'; echo; echo 'web-1 | newest';;\n"
                                     "esac\nexit 0\n")
    r = kuma_app.get("/api/infra/apps/kuma/logs", params={"tail": 1})
    assert r.status_code == 200 and len(r.content) < 4 << 20
    logs = r.json()["logs"]
    assert logs.startswith("[earlier output cut") and logs.rstrip().endswith("web-1 | newest")
    assert kuma_app.get("/api/infra/apps/kuma/logs").json()["logs"].count("newest") == 1


def test_logs_small_output_unchanged(kuma_app):
    assert kuma_app.get("/api/infra/apps/kuma/logs").json()["logs"] == "web-1 | listening\n"


def test_app_page_never_overwrites_or_deletes_an_extension_of_the_owner(fake_docker, fake_caddy):
    docker.app_add("kuma", GOOD, host="kuma.example.com")
    ext = extensions.root() / "app-kuma"
    ext.mkdir(parents=True)
    (ext / "manifest.json").write_text('{"id": "app-kuma", "name": "mine", "type": "page"}')
    (ext / "page.js").write_text("// my own page\n")
    with pytest.raises(ActionError) as e:
        docker.page_create("kuma")
    assert e.value.code == "page_exists" and (ext / "page.js").read_text() == "// my own page\n"
    docker.page_remove("kuma")
    assert (ext / "page.js").read_text() == "// my own page\n"


def test_an_app_secret_never_replaces_the_key_of_another_app(fake_docker, fake_caddy):
    docker.app_add("my-app", GOOD, secrets_=["PASSWORD"])
    first = vault.get("APP_MY_APP_PASSWORD")
    with pytest.raises(ActionError) as e:
        docker.app_add("my", GOOD.replace("3001:3001", "3002:3002"), secrets_=["APP_PASSWORD"])
    assert e.value.code == "secret_exists"
    assert vault.get("APP_MY_APP_PASSWORD") == first and not (docker.apps_dir() / "my").exists()


def test_a_late_purge_leaves_a_new_site_of_the_same_name(fake_docker, fake_caddy):
    docker.app_add("demo", GOOD, host="demo.example.com")
    docker.app_remove("demo")
    caddy.add_site("demo", port=4000, host="demo.example.com")
    docker.app_remove("demo", purge=True)
    assert (fake_caddy / "sites" / "demo.caddy").exists()


def test_app_remove_reports_a_site_that_could_not_be_removed(fake_docker, fake_caddy, monkeypatch):
    docker.app_add("kuma", GOOD, host="kuma.example.com")

    def broken(name):
        raise caddy.CaddyError("caddy refused the new config")
    monkeypatch.setattr(caddy, "remove_site", broken)
    with pytest.raises(ActionError) as e:
        docker.app_remove("kuma", purge=True)
    assert e.value.code == "site_failed"
    assert (docker.apps_dir() / "kuma").exists() and "app:local:kuma" in registry.resources()
    assert docker._meta("kuma")["url"] == "https://kuma.example.com/"
