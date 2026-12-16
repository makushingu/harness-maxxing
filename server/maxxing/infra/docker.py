"""Docker apps on this server, the standard way (`maxxing infra docker|app`, skill `maxxing-infra`, Infra -> Docker).

No catalogue: Claude writes the compose file of an app from its official docs, this module checks it against fixed
rules, puts it in its own folder and starts it; Caddy gives it an HTTPS address.

Rules of an app (checked by `validate`, refused or rewritten):
- **no public port**: every published port is bound to 127.0.0.1 (rewritten, with a note); the address goes through
  Caddy. Refused: `network_mode: host`, `privileged`, host pid/ipc/userns, devices, dangerous capabilities, an
  unconfined security profile, the Docker socket (unless allow_socket), `build:` (images only).
- **fixed layout**: `<apps dir>/<name>/compose.yaml` + `.env` (0600) + data in bind mounts under `./data/` - no named
  volume, no absolute host path (except the read-only clock files), so backup and removal are plain folders.
- **pinned images**: a tag other than `latest`, or a digest.
- **limits**: `mem_limit` 512m unless the file sets one; `restart: unless-stopped` unless it sets one.

Folder: MAXXING_APPS_DIR (default /srv/apps); docker binary: MAXXING_DOCKER_BIN (tests use a fake one).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import yaml

from .. import config
from .actions import ActionError, _err, _run

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}\Z")
ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,60}\Z")
DEFAULT_MEM = "512m"
META = "app.json"
OK_ABS_MOUNTS = {"/etc/localtime", "/etc/timezone"}          # read-only only
BAD_CAPS = {"ALL", "SYS_ADMIN", "NET_ADMIN", "SYS_MODULE", "SYS_PTRACE", "SYS_RAWIO", "DAC_READ_SEARCH", "SYS_BOOT"}
PAGE_PREFIX = "app-"
DAEMON_JSON = {"ip": "127.0.0.1", "log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}}


def apps_dir() -> Path:
    return Path(os.environ.get("MAXXING_APPS_DIR", "/srv/apps"))


def _bin() -> str:
    return os.environ.get("MAXXING_DOCKER_BIN", "docker")


def _docker(*args: str, timeout: int = 120, cwd: Path | None = None) -> tuple[int, str, str]:
    if cwd is None:
        return _run([_bin(), *args], timeout=timeout)
    try:
        r = subprocess.run([_bin(), *args], capture_output=True, text=True, timeout=timeout, errors="replace", cwd=cwd,
                           env={**os.environ, "LC_ALL": "C"})
        return r.returncode, r.stdout, r.stderr
    except FileNotFoundError:
        if not cwd.is_dir():
            return 127, "", f"{cwd}: folder not found"
        return 127, "", "docker: not installed"
    except OSError as e:
        return 126, "", f"docker: {e.strerror or e}"
    except subprocess.TimeoutExpired:
        return 124, "", f"docker took more than {timeout} s"


def _compose(name: str, *args: str, timeout: int = 300) -> tuple[int, str, str]:
    d = apps_dir() / name
    return _docker("compose", "-p", name, "-f", str(d / "compose.yaml"), "--env-file", str(d / ".env"), *args,
                   timeout=timeout, cwd=d)


# ---- the engine ---------------------------------------------------------------------------------
def daemon_json() -> Path:
    return Path(os.environ.get("MAXXING_DOCKER_DAEMON_JSON", "/etc/docker/daemon.json"))


def info() -> dict:
    """{installed, version, compose, running, localhost_default, containers}."""
    if not shutil.which(_bin()):
        return {"installed": False}
    code, out, _ = _docker("version", "--format", "{{.Server.Version}}", timeout=15)
    ccode, cout, _ = _docker("compose", "version", "--short", timeout=15)
    try:
        dj = json.loads(daemon_json().read_text())
    except (OSError, ValueError):
        dj = {}
    n = 0
    if code == 0:
        lcode, lout, _ = _docker("ps", "-aq", timeout=15)
        n = len(lout.split()) if lcode == 0 else 0
    return {"installed": True, "running": code == 0, "version": out.strip() if code == 0 else None,
            "compose": cout.strip() if ccode == 0 else None, "localhost_default": dj.get("ip") == "127.0.0.1",
            "containers": n}


def install(restart: bool = False) -> dict:
    """Docker Engine + compose plugin from Docker's signed apt repository (not `get.docker.com | sh`), then the
    daemon defaults: published ports on 127.0.0.1 unless a file says otherwise, rotated logs. When Docker is already
    there, only the defaults are written; Docker restarts (and with it every container) only with restart=True."""
    from .. import managed
    if managed.active():       # an account of a Hub: Docker does not start inside its container (see docs 55-accounts)
        raise ActionError("Docker apps are not available in an account of an organization: ask your administrator "
                          "to run the app on the organization's server", "managed")
    steps = []
    if not shutil.which(_bin()):
        osr = _os_release()
        distro = osr.get("ID")
        if distro not in ("ubuntu", "debian") or not osr.get("VERSION_CODENAME"):
            raise ActionError("automatic install supports Ubuntu and Debian; install Docker Engine by hand "
                              "(https://docs.docker.com/engine/install/) then run this again", "unsupported_os")
        arch = _run(["dpkg", "--print-architecture"])[1].strip() or "amd64"
        for args in (["apt-get", "update", "-q"], ["apt-get", "install", "-y", "-q", "ca-certificates", "curl"],
                     ["install", "-m", "0755", "-d", "/etc/apt/keyrings"],
                     ["curl", "-fsSL", f"https://download.docker.com/linux/{distro}/gpg", "-o", "/etc/apt/keyrings/docker.asc"],
                     ["chmod", "a+r", "/etc/apt/keyrings/docker.asc"]):
            code, out, err = _run(args, timeout=300)
            if code != 0:
                raise ActionError(f"{args[0]} failed: " + _err(out, err), "install_failed")
        Path("/etc/apt/sources.list.d/docker.list").write_text(
            f"deb [arch={arch} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/{distro} "
            f"{osr['VERSION_CODENAME']} stable\n")
        for args in (["apt-get", "update", "-q"],
                     ["apt-get", "install", "-y", "-q", "docker-ce", "docker-ce-cli", "containerd.io",
                      "docker-buildx-plugin", "docker-compose-plugin"]):
            code, out, err = _run(args, timeout=900)
            if code != 0:
                raise ActionError(f"{args[0]} failed: " + _err(out, err), "install_failed")
        steps.append("installed")
        restart = True                                   # nothing runs yet
    changed = _write_daemon_defaults()
    if changed:
        steps.append("defaults_written")
        if restart:
            code, out, err = _run(["systemctl", "restart", "docker"], timeout=120)
            if code != 0:
                raise ActionError("Docker did not restart: " + _err(out, err), "restart_failed")
            steps.append("restarted")
    return {**info(), "steps": steps, "restart_needed": changed and not restart}


def _os_release() -> dict:
    out = {}
    try:
        for ln in Path("/etc/os-release").read_text().splitlines():
            if "=" in ln:
                k, v = ln.split("=", 1)
                out[k] = v.strip().strip('"')
    except OSError:
        pass
    return out


def _write_daemon_defaults() -> bool:
    p = daemon_json()
    try:
        cur = json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        raise ActionError(f"{p} is not valid JSON: fix it by hand first", "bad_daemon_json") from None
    new = dict(cur)
    for k, v in DAEMON_JSON.items():
        new.setdefault(k, v)
    if new == cur:
        return False
    p.parent.mkdir(parents=True, exist_ok=True)
    config.write_json(p, new)
    return True


# ---- the rules ----------------------------------------------------------------------------------
def _has_var(value) -> bool:
    """True when compose would substitute a variable in `value` ($X or ${X}; $$ is a literal $)."""
    return "$" in str(value).replace("$$", "")


def _port(spec, svc: str, notes: list[str], problems: list[str]):
    """One entry of `ports:`, returned bound to 127.0.0.1 (or None when refused)."""
    if isinstance(spec, dict):
        if _has_var(spec.get("published")):
            problems.append(f"{svc}: port {spec.get('published')} uses a variable: write the numbers")
            return None
        if spec.get("published") in (None, ""):
            problems.append(f"{svc}: port {spec.get('target')} has no host port: give one (e.g. 127.0.0.1:8080:{spec.get('target')})")
            return None
        if spec.get("host_ip") not in ("127.0.0.1",):
            notes.append(f"{svc}: port {spec.get('published')} bound to 127.0.0.1 (was {spec.get('host_ip') or 'every address'})")
        return {**spec, "host_ip": "127.0.0.1"}
    s = str(spec)
    if _has_var(s):
        problems.append(f"{svc}: port '{s}' uses a variable: write the numbers")
        return None
    body, _, proto = s.partition("/")
    ip = None
    if body.startswith("["):                             # [::1]:8080:80
        ip, _, body = body[1:].partition("]:")
    parts = body.split(":")
    if ip is None and len(parts) == 3:
        ip = parts.pop(0)
    num = re.compile(r"^\d+(-\d+)?\Z")
    if len(parts) == 1 and num.match(parts[0]):
        problems.append(f"{svc}: port '{s}' has no host port: write 127.0.0.1:<host port>:{parts[0]}")
        return None
    if len(parts) != 2 or not all(num.match(x) for x in parts) or proto not in ("", "tcp", "udp"):
        problems.append(f"{svc}: port '{s}' is not understood")
        return None
    if ip != "127.0.0.1":
        notes.append(f"{svc}: port {parts[0]} bound to 127.0.0.1 (was {ip or 'every address'})")
    return f"127.0.0.1:{parts[0]}:{parts[1]}" + (f"/{proto}" if proto else "")


def _mount(spec, svc: str, name: str, allow_socket: bool, problems: list[str]):
    """One entry of `volumes:` of a service: a bind mount inside the app folder (./...)."""
    if isinstance(spec, dict):
        typ, src, ro = spec.get("type"), str(spec.get("source") or ""), bool(spec.get("read_only"))
        if typ in ("tmpfs",):
            return spec
        if typ not in ("bind", None) or not src:
            problems.append(f"{svc}: volume {src or spec.get('target')} is a named volume: use a folder, ./data/<x>")
            return None
    else:
        parts = str(spec).split(":")
        if len(parts) == 1:
            problems.append(f"{svc}: anonymous volume {spec}: use a folder, ./data/<x>:{spec}")
            return None
        src, ro = parts[0], len(parts) > 2 and "ro" in parts[2].split(",")
    if _has_var(src):
        problems.append(f"{svc}: volume '{src}' uses a variable: write the path")
        return None
    if src in ("/var/run/docker.sock", "/run/docker.sock"):
        if not allow_socket:
            problems.append(f"{svc}: mounts the Docker socket (full control of the server): refused without --allow-socket")
        return spec
    if src.startswith("/"):
        if src in OK_ABS_MOUNTS and ro:
            return spec
        problems.append(f"{svc}: mounts {src} from the server: keep data in the app folder (./data/...)")
        return None
    if src.startswith("~") or not (src.startswith("./") or src.startswith("../") or src == "."):
        problems.append(f"{svc}: volume '{src}' is a named volume: use a folder, ./data/{src}")
        return None
    rel = os.path.normpath(src)
    if rel == ".." or rel.startswith("../"):
        problems.append(f"{svc}: volume {src} leaves the app folder")
        return None
    return spec


def validate(text: str, name: str = "app", allow_socket: bool = False) -> tuple[dict, list[str]]:
    """Check a compose file against the rules. Returns (the rewritten compose, notes on what changed); raises
    ActionError("invalid_compose") with every problem found."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ActionError(f"the compose file is not valid YAML: {str(e).splitlines()[0]}", "invalid_compose") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("services"), dict) or not doc["services"]:
        raise ActionError("the compose file has no services", "invalid_compose")
    notes: list[str] = []
    problems: list[str] = []
    for key in ("include", "extends"):
        if key in doc:
            problems.append(f"'{key}' is not supported: one self-contained file")
    if doc.get("volumes"):
        problems.append("named volumes (top-level 'volumes:') are not used: keep data in ./data/<x> folders")
    for key in ("configs", "secrets"):
        for cname, c in (doc.get(key) or {}).items() if isinstance(doc.get(key), dict) else ():
            f = c.get("file") if isinstance(c, dict) else None
            if f is not None and (_has_var(f) or str(f).startswith(("/", "~")) or os.path.normpath(str(f)).startswith("..")):
                problems.append(f"{key} {cname}: file {f} must be in the app folder")
    nets = doc.get("networks") if isinstance(doc.get("networks"), dict) else {}
    for nname, n in nets.items():
        n = n if isinstance(n, dict) else {}
        if "host" in (str(nname), str(n.get("name")), str(n.get("driver"))):
            problems.append(f"network {nname}: the host network exposes every port: refused")
    if "version" in doc:
        doc.pop("version")
    for svc, s in doc["services"].items():
        if not isinstance(s, dict):
            problems.append(f"{svc}: not a service")
            continue
        img = s.get("image")
        if s.get("build") is not None:
            problems.append(f"{svc}: 'build' is not supported: use a published image")
        if not img:
            problems.append(f"{svc}: no image")
        elif "@sha256:" not in str(img):
            last = str(img).rsplit("/", 1)[-1]
            tag = last.split(":", 1)[1] if ":" in last else ""
            if not tag or tag == "latest" or _has_var(img):
                problems.append(f"{svc}: image {img} is not pinned: give a version tag (not latest)")
        if s.get("network_mode") == "host":
            problems.append(f"{svc}: network_mode host exposes every port: refused")
        if s.get("privileged"):
            problems.append(f"{svc}: privileged containers are refused")
        for k in ("pid", "ipc", "userns_mode", "uts", "cgroup"):
            if s.get(k) == "host":
                problems.append(f"{svc}: {k}: host is refused")
        for k in ("devices", "device_cgroup_rules", "gpus", "volumes_from", "cgroup_parent"):
            if s.get(k):
                problems.append(f"{svc}: {k} is refused")
        caps = {str(c).upper().removeprefix("CAP_") for c in s.get("cap_add") or []}
        if caps & BAD_CAPS:
            problems.append(f"{svc}: capability {', '.join(sorted(caps & BAD_CAPS))} refused")
        if any("unconfined" in str(o) for o in s.get("security_opt") or []):
            problems.append(f"{svc}: an unconfined security profile is refused")
        for f in ([s["env_file"]] if isinstance(s.get("env_file"), (str, dict)) else s.get("env_file") or []):
            p = f.get("path") if isinstance(f, dict) else f
            if _has_var(p) or str(p).startswith("/") or os.path.normpath(str(p)).startswith(".."):
                problems.append(f"{svc}: env_file {p} must be in the app folder")
        if s.get("ports"):
            s["ports"] = [x for x in (_port(p, svc, notes, problems) for p in s["ports"]) if x is not None]
        if s.get("volumes"):
            s["volumes"] = [x for x in (_mount(v, svc, name, allow_socket, problems) for v in s["volumes"]) if x is not None]
        limits = ((s.get("deploy") or {}).get("resources") or {}).get("limits") or {}
        if not s.get("mem_limit") and not limits.get("memory"):
            s["mem_limit"] = DEFAULT_MEM
            notes.append(f"{svc}: memory limited to {DEFAULT_MEM} (set mem_limit to change)")
        if not s.get("restart"):
            s["restart"] = "unless-stopped"
    if problems:
        raise ActionError("the compose file breaks the rules:\n- " + "\n- ".join(problems), "invalid_compose")
    return doc, notes


def published_ports(doc: dict) -> list[int]:
    out = []
    for s in doc.get("services", {}).values():
        for p in s.get("ports") or []:
            host = p.get("published") if isinstance(p, dict) else str(p).split(":")[1]
            if str(host).isdigit():
                out.append(int(host))
    return out


# ---- apps ---------------------------------------------------------------------------------------
def _meta(name: str) -> dict:
    try:
        m = json.loads((apps_dir() / name / META).read_text())
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_meta(name: str, meta: dict) -> None:
    p = apps_dir() / name / META
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2))
    tmp.replace(p)


def _need(name: str) -> dict:
    if not NAME_RE.match(name or "") or not (apps_dir() / name / "compose.yaml").exists():
        raise ActionError(f"no app named {name} (see maxxing infra app list)", "not_found")
    return _meta(name)


def _wait_port(port: int, seconds: int) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return True
        except OSError:
            time.sleep(2)
    return False


def _harness_host() -> str | None:
    from .build import harness_host
    return harness_host(config.load_config().get("public_url"))


def app_add(name: str, compose: str, host: str | None = None, port: int | None = None, project: str | None = None,
            env: dict[str, str] | None = None, secrets_: list[str] | None = None, allow_socket: bool = False,
            wait: int = 120) -> dict:
    """Check the compose file, write <apps dir>/<name>/, start it, wait for its port, give it its Caddy site
    (host = its own address; none = reachable only from the server). env: plain values for .env; secrets_: names
    of values generated here, kept in the vault as APP_<NAME>_<KEY> and written only to .env."""
    from . import caddy, registry
    if not NAME_RE.match(name or ""):
        raise ActionError("app names use a-z, 0-9 and -, start with a letter (2-31 characters)", "invalid_name")
    d = apps_dir() / name
    if d.exists():
        raise ActionError(f"an app named {name} already exists ({d})", "exists")
    if host:
        caddy.check_name(name, project)
    doc, notes = validate(compose, name, allow_socket)
    ports = published_ports(doc)
    if port is None and host:
        if not ports:
            raise ActionError("the app publishes no port: add one (127.0.0.1:<port>:<container port>) or give no --host",
                              "no_port")
        port = ports[0]
    if port is not None and port not in ports:
        raise ActionError(f"port {port} is not published by the compose file (published: {ports or 'none'})", "no_port")
    taken = {p for p in ports if _port_busy(p)}
    if taken:
        raise ActionError(f"port {', '.join(map(str, sorted(taken)))} is already used on this server: pick another host port",
                          "port_taken")
    st = info()
    if not st.get("installed") or not st.get("running"):
        raise ActionError("Docker is not installed or not running: maxxing infra docker install", "no_docker")
    env = dict(env or {})
    keys = []
    from .. import vault
    for k in secrets_ or []:
        if not ENV_KEY_RE.match(k):
            raise ActionError(f"secret name {k}: use A-Z, 0-9 and _", "invalid_env")
        env[k] = secrets.token_urlsafe(24)
    for k, v in env.items():
        if not ENV_KEY_RE.match(k) or "\n" in str(v):
            raise ActionError(f"variable {k}: names use A-Z, 0-9 and _, values one line", "invalid_env")
    d.mkdir(parents=True)
    try:
        (d / "data").mkdir()
        (d / "compose.yaml").write_text("# written by `maxxing infra app add` - rules: maxxing-infra skill\n"
                                        + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
        envf = d / ".env"
        envf.touch(mode=0o600)
        envf.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        os.chmod(envf, 0o600)
        for k in secrets_ or []:
            key = f"APP_{name.upper().replace('-', '_')}_{k}"
            try:                                         # my-app + PASSWORD and my + APP_PASSWORD share a name
                vault.put(key, env[k], note=f"Docker app {name} (maxxing infra app)", expose=False, create=True)
            except vault.VaultError as e:
                raise ActionError(f"cannot keep the secret {k} as {key}: {e}", "secret_exists") from e
            keys.append(key)
        code, out, err = _compose(name, "config", "-q", timeout=60)
        if code != 0:
            raise ActionError("docker compose refused the file: " + _err(out, err), "invalid_compose")
        code, out, err = _compose(name, "up", "-d", "--quiet-pull", timeout=900)
        if code != 0:
            raise ActionError("the app did not start: " + _err(out, err), "start_failed")
    except BaseException:
        _compose(name, "down", timeout=120)
        shutil.rmtree(d, ignore_errors=True)
        for k in keys:
            vault.delete(k)
        raise
    images = {svc: s.get("image") for svc, s in doc["services"].items()}
    meta = {"name": name, "created": int(time.time()), "images": images, "port": port, "host": host,
            "project": project, "vault_keys": keys, "page": None}
    _save_meta(name, meta)
    up = _wait_port(port, wait) if port else True
    url = None
    if host:
        try:
            res = caddy.add_site(name, port=port, host=host, project=project, kind="app")
            url = res["url"]
        except caddy.CaddyError as e:
            notes.append(f"the app runs but its address was not created: {e}")
    meta["url"] = url
    _save_meta(name, meta)
    _declare(name, meta)
    return {"name": name, "dir": str(d), "url": url, "port": port, "answering": up, "notes": notes, "vault_keys": keys}


def _declare(name: str, meta: dict) -> None:
    from . import registry
    registry.declare(f"app:local:{name}", kind="app", name=name, server="local", project=meta.get("project"),
                     urls=[meta["url"]] if meta.get("url") else [], vault_keys=meta.get("vault_keys") or None,
                     recipe={"type": "docker-app", "dir": str(apps_dir() / name), "port": meta.get("port"),
                             "host": meta.get("host"), "page": meta.get("page"), "url": meta.get("url")})


def _port_busy(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def app_list() -> list[dict]:
    d = apps_dir()
    out = []
    for p in sorted(d.iterdir()) if d.is_dir() else []:
        if (p / "compose.yaml").exists() and NAME_RE.match(p.name):
            out.append({"name": p.name, **_meta(p.name), "dir": str(p)})
    return out


def app_status(name: str) -> dict:
    meta = _need(name)
    code, out, err = _compose(name, "ps", "-a", "--format", "json", timeout=30)
    conts = []
    for ln in out.splitlines() if code == 0 else []:
        try:
            x = json.loads(ln)
        except ValueError:
            continue
        for c in x if isinstance(x, list) else [x]:
            conts.append({"service": c.get("Service"), "name": c.get("Name"), "image": c.get("Image"),
                          "state": c.get("State"), "status": c.get("Status"), "health": c.get("Health")})
    return {**meta, "dir": str(apps_dir() / name), "containers": conts,
            "error": None if code == 0 else _err(out, err)}


LOGS_MAX = 1 << 20  # bytes of logs returned: --tail counts lines, and one line can be huge


def _compose_tail(name: str, *args: str, timeout: int, cap: int = LOGS_MAX) -> tuple[int, str, str, bool]:
    """_compose that keeps only the last `cap` bytes of stdout (and the first `cap` of stderr) in memory;
    the last value says whether stdout was cut."""
    d = apps_dir() / name
    cmd = [_bin(), "compose", "-p", name, "-f", str(d / "compose.yaml"), "--env-file", str(d / ".env"), *args]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=d,
                             env={**os.environ, "LC_ALL": "C"})
    except FileNotFoundError:
        return 127, "", f"{d}: folder not found" if not d.is_dir() else "docker: not installed", False
    except OSError as e:
        return 126, "", f"docker: {e.strerror or e}", False
    err = bytearray()

    def drain_err() -> None:
        with contextlib.suppress(OSError, ValueError):
            while chunk := p.stderr.read1(1 << 16):
                if len(err) < cap:
                    err.extend(chunk[:cap - len(err)])
    t = threading.Thread(target=drain_err, daemon=True)
    t.start()
    expired: list[bool] = []

    def expire() -> None:
        expired.append(True)
        p.kill()
    timer = threading.Timer(timeout, expire)
    timer.start()
    out, cut = bytearray(), False
    try:
        with contextlib.suppress(OSError, ValueError):
            while chunk := p.stdout.read1(1 << 16):
                out += chunk
                if len(out) > 2 * cap:
                    del out[:-cap]
                    cut = True
        code = p.wait()
    finally:
        timer.cancel()
        t.join(5)
        p.stdout.close()
        p.stderr.close()
    if expired:
        return 124, "", f"docker took more than {timeout} s", False
    if len(out) > cap:
        del out[:-cap]
        cut = True
    if cut:  # start at a whole line
        nl = out.find(b"\n")
        if 0 <= nl < len(out) - 1:
            del out[:nl + 1]
    return code, out.decode(errors="replace"), err.decode(errors="replace"), cut


def app_logs(name: str, tail: int = 200) -> str:
    _need(name)
    code, out, err, cut = _compose_tail(name, "logs", "--no-color", "--tail", str(max(1, min(int(tail), 5000))),
                                        timeout=30)
    if code != 0:
        raise ActionError("cannot read the logs: " + _err(out, err), "logs_failed")
    head = f"[earlier output cut: only the last {LOGS_MAX >> 20} MiB of the logs are shown]\n" if cut else ""
    return head + out + err


def app_action(name: str, verb: str) -> dict:
    _need(name)
    if verb not in ("start", "stop", "restart"):
        raise ActionError("start, stop or restart", "invalid_action")
    args = ["up", "-d"] if verb == "start" else [verb]
    code, out, err = _compose(name, *args, timeout=300)
    if code != 0:
        raise ActionError(f"{verb} failed: " + _err(out, err), f"{verb}_failed")
    return app_status(name)


def app_remove(name: str, purge: bool = False) -> dict:
    """Stop and remove the containers, the address and the page; the folder (data, .env) stays unless purge."""
    from . import caddy, registry
    meta = _need(name)
    code, out, err = _compose(name, "down", "--remove-orphans", timeout=300)
    if code != 0:
        raise ActionError("docker compose down failed: " + _err(out, err), "down_failed")
    if meta.get("page"):
        page_remove(name)
    if meta.get("url"):
        try:
            caddy.remove_site(name)
        except caddy.CaddyError as e:
            if e.code != "not_found":                   # the address still points at the stopped app: keep it known
                raise ActionError(f"the app is stopped but its address could not be removed: {e}", "site_failed") from e
        meta["url"] = None                              # a later --purge must not remove a new site of that name
        _save_meta(name, meta)
    registry.forget(f"app:local:{name}")
    d = apps_dir() / name
    if purge:
        from .. import vault
        for k in meta.get("vault_keys") or []:
            vault.delete(k)
        shutil.rmtree(d)
    return {"name": name, "removed": True, "data_kept": None if purge else str(d)}


# ---- a page of Harness that shows the app (an extension with an iframe) ----------------------------
def _ext_dir(name: str) -> Path:
    from .. import extensions
    return extensions.root() / f"{PAGE_PREFIX}{name}"


PAGE_JS = """// Written by `maxxing infra app page` - the app %(name)s inside Harness. Remove: maxxing infra app page %(name)s --off
const URL_ = %(url)s
export function mount(el, ctx) {
  el.style.cssText = 'display:flex;flex-direction:column;height:100%%;min-height:70vh'
  const bar = document.createElement('div')
  bar.style.cssText = 'display:flex;gap:8px;align-items:center;padding:0 0 8px;font-size:13px'
  const hint = document.createElement('span')
  hint.className = 'ui-muted'
  hint.textContent = ctx.lang === 'fr' ? 'Page blanche ou connexion refusée ? Ouvre-la dans un onglet.' : 'Blank page or sign-in refused? Open it in a tab.'
  const open = document.createElement('a')
  open.href = URL_; open.target = '_blank'; open.rel = 'noopener'
  open.className = 'ui-btn ui-outline ui-sm'
  open.textContent = ctx.lang === 'fr' ? 'Ouvrir dans un onglet' : 'Open in a tab'
  open.style.marginLeft = 'auto'
  bar.append(hint, open)
  const f = document.createElement('iframe')
  f.src = URL_
  f.title = %(title)s
  f.setAttribute('allow', 'clipboard-read; clipboard-write; fullscreen')
  f.style.cssText = 'flex:1;width:100%%;border:1px solid var(--border, #8884);border-radius:12px;background:#fff'
  el.append(bar, f)
  return () => el.replaceChildren()
}
"""


def _page_is_ours(d: Path) -> bool:
    """The folder holds the page written by page_create (its page.js starts with our header line)."""
    try:
        with open(d / "page.js", encoding="utf-8", errors="replace") as f:
            return f.readline().startswith(PAGE_JS.split("%", 1)[0])
    except OSError:
        return False


def page_create(name: str) -> dict:
    """A page of Harness (extension app-<name>) showing the app in an iframe, and the app's site told that Harness
    may show it (frame-ancestors: only the Harness address)."""
    from . import caddy
    meta = _need(name)
    if not meta.get("url"):
        raise ActionError("the app has no address: add it with --host first", "no_url")
    d = _ext_dir(name)
    if d.exists() and not _page_is_ours(d):
        raise ActionError(f"an extension {d.name} already exists and was not made by `maxxing infra app page`",
                          "page_exists")
    hh = _harness_host()
    notes = []
    if hh:
        caddy.set_frame_parent(name, f"https://{hh}")
        if _site(meta["url"]) != _site(f"https://{hh}"):
            notes.append("the app and Harness are not on the same domain: a sign-in inside the page may be refused "
                         "by the browser (use the Open in a tab button)")
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(json.dumps({"id": d.name, "name": name, "type": "page", "icon": "app-window",
                                                 "version": "1.0.0", "api": 1}, indent=2))
    (d / "page.js").write_text(PAGE_JS % {"name": name, "url": json.dumps(meta["url"]), "title": json.dumps(name)})
    meta["page"] = d.name
    _save_meta(name, meta)
    _declare(name, meta)
    return {"name": name, "page": d.name, "route": f"/x/{d.name}", "notes": notes}


def page_remove(name: str) -> dict:
    from . import caddy
    meta = _need(name)
    if _page_is_ours(_ext_dir(name)):                   # an extension app-<name> of the owner's own stays
        shutil.rmtree(_ext_dir(name), ignore_errors=True)
    if meta.get("url"):
        try:
            caddy.set_frame_parent(name, None)
        except caddy.CaddyError:
            pass
    meta["page"] = None
    _save_meta(name, meta)
    if (apps_dir() / name / "compose.yaml").exists():
        _declare(name, meta)
    return {"name": name, "page": None}


def _site(url: str) -> str:
    from .build import registrable
    host = url.split("://", 1)[-1].split("/", 1)[0]
    return registrable(host)
