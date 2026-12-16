"""The Hub: several accounts on one server (Settings -> Features -> Accounts, config `accounts_feature`, off by
default; `maxxing hub`, the Accounts page, skill `maxxing-accounts`).

Each account is a **system container** (Incus) with a full Harness of its own inside: its workspace, its keys, its
Claude sign-in, its jobs, its messaging. The Harness of the host stays the administrator's own and gets this module:

    <state>/hub/org.json        the organization: name, domain, default limits, feature rules, organization keys,
                                Claude connection given to accounts, brand
    <state>/hub/accounts.json   the accounts: id, name, limits, per-account choices, host port, entry key, status
    <state>/hub/brand/          the organization's logo files
    <state>/hub/logs/<id>.log   what creating / updating an account printed
    <state>/hub/journal.jsonl   what the administrator did (created, entered, suspended, deleted...)
    <workspace>/shared/         the shared folder (the organization's `share`, off by default): this folder of the
                                host, shown in every account at the same place of its workspace (an Incus disk device
                                with `shift`), read and written by all of them

An account `alice` of the domain `example.com`:
    container `hm-alice` -> its Harness on 127.0.0.1:8787 inside -> Incus proxy device -> 127.0.0.1:<port> of the host
    -> a Caddy site of the host `alice.example.com` (HTTPS).
The account runs the **same code as the host** (pushed from the host's install folder and installed with
`SOURCE_DIR`), and is told the organization's rules with `maxxing managed apply` (maxxing/managed.py).

Feature rules, per feature of managed.FEATURES - `mode`:
    "all"      the same value for every account (`value`), locked
    "account"  the administrator chooses account by account (the account's `features`, default `value`), locked
    "free"     each account decides in its own Settings (the default)
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

from .. import __version__, config, managed
from . import incus
from .incus import IncusError

ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}\Z")
RESERVED = {"www", "mail", "hub", "admin", "api", "app", "root", "host", "default", "template", "smtp", "imap", "ns",
            "update"}                       # `update`: the unit maxxing-hub-update is the update of every account
MODES = ("all", "account", "free")
PORTS = range(18800, 19000)
INNER_PORT = 8787
DEFAULT_IMAGE = "images:ubuntu/24.04"
DEFAULT_LIMITS = {"cpu": 2, "memory_gb": 3, "disk_gb": 30}
LIMIT_RANGE = {"cpu": (1, 256), "memory_gb": (1, 2048), "disk_gb": (5, 16384)}
SNAPSHOT = "before-update"
MARK = "user.harness-account"            # set on a container at its launch: the account's `tag` (whose container it is)
INSTALL_TIMEOUT = 45 * 60
SERVICE = "claude-maxxing"               # the Harness service inside an account's container (install.sh)
SHARE_DEVICE = "shared"
SHARE_INNER = "/root/maxxing/shared"     # inside an account: its workspace (where the Hub installs it) + shared
SHARE_WARN = 20 * 2**30                  # the shared folder counts in no account's disk limit: said from this size
_share_seen: tuple[float, int | None] = (0.0, None)      # (time, bytes) of the last measure of the shared folder
_cpu_seen: dict[str, tuple[float, int]] = {}     # container -> (time, cpu ns) of the last look (processor share)


class HubError(Exception):
    def __init__(self, message: str, code: str = "invalid", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


# ---- state ------------------------------------------------------------------------------------------------
def enabled() -> bool:
    return bool(config.load_config().get("accounts_feature", False))


def root() -> Path:
    d = config.STATE / "hub"
    d.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(d, 0o700)
    return d


def brand_dir() -> Path:
    d = root() / "brand"
    d.mkdir(exist_ok=True)
    return d


def log_path(aid: str) -> Path:
    d = root() / "logs"
    d.mkdir(exist_ok=True)
    return d / f"{aid}.log"


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    """One writer of the Hub's files at a time, across processes (the server, the CLI, a creation running apart)."""
    with open(root() / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def _busy(aid: str) -> Iterator[None]:
    """One long action on an account at a time (creation, update, deletion), across processes: a second one is
    refused at once (409 `busy`) instead of racing the first."""
    d = root() / "locks"
    d.mkdir(exist_ok=True)
    with open(d / f"{aid}.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HubError(f"{aid} is being created, updated or deleted right now: try again when it is done",
                           "busy", 409) from None
        yield


def container(aid: str) -> str:
    return f"hm-{aid}"


def journal(action: str, account: str = "", detail: str = "") -> None:
    line = json.dumps({"at": int(time.time()), "action": action, "account": account, "detail": detail[:300]})
    with open(root() / "journal.jsonl", "a") as f:
        f.write(line + "\n")
    with contextlib.suppress(OSError):
        os.chmod(root() / "journal.jsonl", 0o600)


def journal_tail(n: int = 100) -> list[dict]:
    f = root() / "journal.jsonl"
    if not f.exists():
        return []
    out = []
    for line in f.read_text().splitlines()[-n:]:
        with contextlib.suppress(ValueError):
            out.append(json.loads(line))
    return out[::-1]


# ---- the organization -------------------------------------------------------------------------------------
def _limits(raw: Any, base: dict) -> dict:
    out = dict(base)
    for k, (lo, hi) in LIMIT_RANGE.items():
        v = (raw or {}).get(k) if isinstance(raw, dict) else None
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise HubError(f"{k} must be a whole number between {lo} and {hi}", "invalid_limits")
        out[k] = v
    return out


def org() -> dict:
    d = config.read_json(root() / "org.json", {})
    d = d if isinstance(d, dict) else {}
    feats = {}
    for k in managed.FEATURES:
        r = (d.get("features") or {}).get(k) if isinstance(d.get("features"), dict) else None
        r = r if isinstance(r, dict) else {}
        feats[k] = {"mode": r.get("mode") if r.get("mode") in MODES else "free", "value": bool(r.get("value", True))}
    brand = d.get("brand") if isinstance(d.get("brand"), dict) else {}
    cl = d.get("claude") if d.get("claude") in ("api_key", "token") else None
    return {"name": str(d.get("name") or ""), "domain": str(d.get("domain") or ""),
            "image": str(d.get("image") or DEFAULT_IMAGE),
            "limits": {**DEFAULT_LIMITS, **{k: v for k, v in (d.get("limits") or {}).items() if k in DEFAULT_LIMITS}},
            "features": feats, "keys": [k for k in (d.get("keys") or []) if isinstance(k, str)],
            "claude": cl if cl and config.get_secret("hub_org_claude") else None, "share": bool(d.get("share")),
            "brand": {"name": str(brand.get("name") or ""), "logo": bool(_logo(False)), "logo_dark": bool(_logo(True))}}


def set_org(changes: dict) -> dict:
    """Changes the organization (only the given fields). Accounts are told by `sync_all()`."""
    from ..infra.caddy import HOST_RE
    from .. import vault
    with _locked():
        raw = config.read_json(root() / "org.json", {})
        raw = raw if isinstance(raw, dict) else {}
        if "name" in changes:
            name = str(changes["name"] or "").strip()
            if name and not managed._NAME.match(name):          # noqa: SLF001 - the same rule on both sides
                raise HubError("the name is 1 to 40 characters, without < or >", "invalid_name")
            raw["name"] = name
        if "domain" in changes:
            dom = str(changes["domain"] or "").strip().lower().strip(".")
            if dom and not HOST_RE.match(dom):
                raise HubError(f"{dom} is not a domain name (example.com)", "invalid_domain")
            if dom and dom != raw.get("domain") and any(a["status"] != "deleted" for a in accounts()):
                raise HubError("the domain cannot change while accounts exist (their addresses use it)", "domain_in_use")
            raw["domain"] = dom
        if "image" in changes:
            img = str(changes["image"] or "").strip()
            if img and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:/._-]{0,120}", img):
                raise HubError("not an Incus image name", "invalid_image")
            raw["image"] = img
        if "limits" in changes:
            raw["limits"] = _limits(changes["limits"], {**DEFAULT_LIMITS, **(raw.get("limits") or {})})
        if "features" in changes:
            feats = dict(raw.get("features") or {})
            for k, r in (changes["features"] or {}).items():
                if k not in managed.FEATURES or not isinstance(r, dict) or r.get("mode") not in MODES:
                    raise HubError(f"unknown feature rule: {k}", "invalid_feature")
                feats[k] = {"mode": r["mode"], "value": bool(r.get("value", True))}
            raw["features"] = feats
        if "keys" in changes:
            names = list(dict.fromkeys(str(k) for k in changes["keys"] or []))
            for n in names:
                if vault.get(n) is None:
                    raise HubError(f"no key named {n} in the Keys vault of this server", "unknown_key")
            raw["keys"] = names
        if "share" in changes:
            raw["share"] = bool(changes["share"])
            if raw["share"]:
                _share_folder()
        if "brand_name" in changes:
            name = str(changes["brand_name"] or "").strip()
            if name and not managed._NAME.match(name):          # noqa: SLF001
                raise HubError("the product name is 1 to 40 characters, without < or >", "invalid_name")
            raw.setdefault("brand", {})["name"] = name
        config.write_json(root() / "org.json", raw, mode=0o600)
    return org()


def set_org_claude(kind: str | None, value: str = "") -> dict:
    """The Claude connection the administrator gives to accounts: an API key ("api_key"), or a subscription token
    of `claude setup-token` ("token" - a subscription is personal: sharing it is the administrator's own call)."""
    if kind not in (None, "api_key", "token"):
        raise HubError("the connection is an API key or a subscription token", "invalid_claude")
    if kind and not (20 <= len(value) <= 4096 and value.isprintable() and " " not in value):
        raise HubError("that does not look like a key or a token", "invalid_claude")
    with _locked():
        raw = config.read_json(root() / "org.json", {})
        raw = raw if isinstance(raw, dict) else {}
        raw["claude"] = kind
        config.set_secrets({"hub_org_claude": value if kind else None})
        config.write_json(root() / "org.json", raw, mode=0o600)
    return org()


def _logo(dark: bool) -> Path | None:
    for ext in managed.LOGO_TYPES:
        f = brand_dir() / f"{'logo_dark' if dark else 'logo'}.{ext}"
        if f.is_file():
            return f
    return None


def set_logo(data: bytes | None, kind: str = "png", dark: bool = False) -> None:
    if data is not None and (kind not in managed.LOGO_TYPES or not 0 < len(data) <= managed.LOGO_MAX):
        raise HubError("the logo is a PNG, SVG, WebP or JPEG image of 512 KB at most", "invalid_logo")
    if data is not None and kind == "svg" and re.search(rb"<script|\son\w+\s*=|javascript:", data, re.I):
        raise HubError("this SVG contains a script: export it without", "invalid_logo")
    stem = "logo_dark" if dark else "logo"
    for old in brand_dir().glob(f"{stem}.*"):
        old.unlink()
    if data is not None:
        f = brand_dir() / f"{stem}.{kind}"
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, f)


def logo_file(dark: bool = False) -> tuple[Path, str] | None:
    f = _logo(dark) or (_logo(False) if dark else None)
    return (f, managed.LOGO_TYPES[f.suffix[1:]]) if f else None


# ---- the accounts -----------------------------------------------------------------------------------------
def _raw_accounts() -> list[dict]:
    d = config.read_json(root() / "accounts.json", {})
    rows = d.get("accounts") if isinstance(d, dict) else None
    return [a for a in rows if isinstance(a, dict) and ID_RE.match(str(a.get("id") or ""))] if isinstance(rows, list) else []


def _save(rows: list[dict]) -> None:
    config.write_json(root() / "accounts.json", {"version": 1, "accounts": rows}, mode=0o600)


def accounts() -> list[dict]:
    return _raw_accounts()


def account(aid: str) -> dict:
    a = next((a for a in _raw_accounts() if a["id"] == aid), None)
    if a is None:
        raise HubError(f"no account named {aid}", "not_found", 404)
    return a


def _edit(aid: str, **changes: Any) -> dict:
    with _locked():
        rows = _raw_accounts()
        a = next((a for a in rows if a["id"] == aid), None)
        if a is None:
            raise HubError(f"no account named {aid}", "not_found", 404)
        a.update(changes)
        _save(rows)
        return dict(a)


def host_of(aid: str, o: dict | None = None) -> str:
    return f"{aid}.{(o or org())['domain']}"


def url_of(aid: str, o: dict | None = None) -> str:
    return f"https://{host_of(aid, o)}"


def shown(a: dict, o: dict | None = None) -> dict:
    """An account as the API gives it: never its entry key."""
    o = o or org()
    out = {k: v for k, v in a.items() if k != "enter_key"}
    out["url"] = url_of(a["id"], o) if o["domain"] else ""
    out["container"] = container(a["id"])
    out["rules"] = resolve(o, a)
    return out


def resolve(o: dict, a: dict) -> dict[str, dict]:
    """{feature: {value, locked}} the account is told: only the features it does not decide itself."""
    out = {}
    own = a.get("features") if isinstance(a.get("features"), dict) else {}
    for k, r in o["features"].items():
        if r["mode"] == "all":
            out[k] = {"value": r["value"], "locked": True}
        elif r["mode"] == "account":
            out[k] = {"value": bool(own.get(k, r["value"])), "locked": True}
    return out


def _check_password(pw: Any) -> str:
    if not isinstance(pw, str) or len(pw) < 8 or len(pw) > 200 or "\0" in pw:
        raise HubError("the password is 8 to 200 characters", "weak_password")
    return pw


def _features(raw: Any) -> dict[str, bool]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or any(k not in managed.FEATURES for k in raw):
        raise HubError("unknown feature", "invalid_feature")
    return {k: bool(v) for k, v in raw.items()}


def _free_port(rows: list[dict]) -> int:
    used = {a.get("port") for a in rows}
    for p in PORTS:
        if p not in used:
            return p
    raise HubError("no free port left for a new account", "full", 409)


def create(aid: str, name: str = "", password: str = "", limits: dict | None = None,
           features: dict | None = None, claude: str = "own") -> dict:
    """Records a new account (status `creating`); `provision()` then builds it. The password waits in a file only
    root reads, removed as soon as the account has it."""
    o = org()
    if not o["domain"]:
        raise HubError("set the domain of the accounts first (Accounts -> Organization)", "no_domain", 409)
    aid = (aid or "").strip().lower()
    if not ID_RE.match(aid) or aid in RESERVED or aid.endswith("-"):
        raise HubError("an account name is 2 to 31 characters: a-z, 0-9 and -, starting with a letter", "invalid_id")
    if claude not in ("own", "org"):
        raise HubError("claude is own or org", "invalid_claude")
    if claude == "org" and not o["claude"]:
        raise HubError("the organization has no Claude connection to give (Accounts -> Organization)", "no_org_claude", 409)
    pw = _check_password(password)
    with _locked():
        rows = _raw_accounts()
        if any(a["id"] == aid for a in rows):
            raise HubError(f"an account named {aid} already exists", "exists", 409)
        a = {"id": aid, "name": (name or aid).strip()[:60], "created": int(time.time()), "status": "creating",
             "step": "queued", "error": "", "port": _free_port(rows), "limits": _limits(limits, o["limits"]),
             "features": _features(features), "claude": claude, "enter_key": secrets.token_hex(32), "version": "",
             "tag": secrets.token_hex(8)}
        pend = root() / "pending"
        pend.mkdir(exist_ok=True)
        os.chmod(pend, 0o700)
        config.write_json(pend / f"{aid}.json", {"password": pw}, mode=0o600)
        rows.append(a)
        _save(rows)
    journal("create", aid)
    return a


def update(aid: str, changes: dict) -> dict:
    """Name, limits, per-account features, Claude connection. Limits and rules are applied at once on a built account."""
    a = account(aid)
    o = org()
    new: dict[str, Any] = {}
    if "name" in changes:
        new["name"] = str(changes["name"] or aid).strip()[:60]
    if "limits" in changes:
        new["limits"] = _limits(changes["limits"], a.get("limits") or o["limits"])
    if "features" in changes:
        new["features"] = {**(a.get("features") or {}), **_features(changes["features"])}
    if "claude" in changes:
        if changes["claude"] not in ("own", "org"):
            raise HubError("claude is own or org", "invalid_claude")
        if changes["claude"] == "org" and not o["claude"]:
            raise HubError("the organization has no Claude connection to give", "no_org_claude", 409)
        new["claude"] = changes["claude"]
    if "limits" in new and a["status"] in ("running", "stopped"):
        apply_limits({**a, "limits": new["limits"]})        # recorded only once the container has them
    a = _edit(aid, **new)
    if a["status"] == "running" and new:
        sync(aid)
    journal("update", aid, ", ".join(sorted(new)))
    return a


# ---- the shared folder ----------------------------------------------------------------------------------------
def share_dir() -> Path:
    return config.workspace() / "shared"


def share_on() -> bool:
    """Read at every turn of the host's sessions (managed.share_path): the one field, not the whole organization."""
    d = config.read_json(root() / "org.json", {})
    return bool(isinstance(d, dict) and d.get("share"))


def _share_folder() -> Path:
    d = share_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _share(name: str, on: bool) -> bool:
    """Plugs the shared folder into an account's container, or takes it out (the files stay on the host)."""
    if on:
        return incus.set_disk(name, SHARE_DEVICE, str(_share_folder()), SHARE_INNER)
    return incus.remove_device(name, SHARE_DEVICE)


def share_all(o: dict | None = None) -> dict[str, str]:
    """The shared folder in every built account, as the organization says (running or stopped: Incus keeps the
    device). {account: the error} of those it failed on."""
    on = (o or org())["share"]
    out = {}
    for a in accounts():
        if a["status"] in ("running", "stopped"):
            try:
                if _share(container(a["id"]), on):
                    journal("share", a["id"], "on" if on else "off")
            except IncusError as e:
                out[a["id"]] = str(e)
    return out


def share_status(o: dict | None = None) -> dict:
    """{on, path, size, warn}: `size` in bytes (measured at most once a minute; None when it took too long)."""
    global _share_seen
    on = (o or org())["share"]
    d = share_dir()
    size = None
    if on and d.is_dir():
        if time.time() - _share_seen[0] > 60:
            try:
                r = subprocess.run(["du", "-sk", str(d)], capture_output=True, text=True, timeout=10)
                size = int(r.stdout.split()[0]) * 1024 if r.stdout.split() else None
            except (OSError, ValueError, subprocess.TimeoutExpired):
                size = None
            _share_seen = (time.time(), size)
        size = _share_seen[1]
    return {"on": on, "path": str(d), "size": size, "warn": bool(size and size >= SHARE_WARN)}


# ---- building an account ------------------------------------------------------------------------------------
def document(a: dict, o: dict | None = None, password: str | None = None) -> dict:
    """What `maxxing managed apply` gets inside the account's container."""
    from .. import vault
    o = o or org()
    doc: dict[str, Any] = {"v": 1, "org": o["name"], "account": a["id"], "display": a.get("name") or a["id"],
                           "hub_url": (config.load_config().get("public_url") or "").rstrip("/"),
                           "public_url": url_of(a["id"], o), "enter_key": a["enter_key"],
                           "features": resolve(o, a), "keys": {}, "claude": None, "brand": {"name": o["brand"]["name"]},
                           "share": SHARE_INNER if o["share"] else None}
    for n in o["keys"]:
        v = vault.get(n)
        if v:
            doc["keys"][n] = v
    if a.get("claude") == "org" and o["claude"]:
        doc["claude"] = {"kind": o["claude"], "value": config.get_secret("hub_org_claude")}
    for dark in (False, True):
        f = _logo(dark)
        if f:
            doc["brand"]["logo_dark" if dark else "logo"] = {"type": f.suffix[1:],
                                                             "data": base64.b64encode(f.read_bytes()).decode()}
    if password:
        doc["password"] = password
    return doc


def _settings(a: dict) -> dict[str, str]:
    lim = a.get("limits") or DEFAULT_LIMITS
    return {"limits.cpu": str(lim["cpu"]), "limits.memory": f"{lim['memory_gb']}GiB",
            "security.nesting": "true",           # Docker apps and the agents' sandbox inside the account
            "boot.autostart": "true"}


def apply_limits(a: dict) -> list[str]:
    """Processor, memory and disk of the container. Returns notes (a pool that cannot limit the disk)."""
    name = container(a["id"])
    s = _settings(a)
    incus.set_config(name, {k: s[k] for k in ("limits.cpu", "limits.memory")})
    if not incus.set_root_size(name, f"{(a.get('limits') or DEFAULT_LIMITS)['disk_gb']}GiB"):
        return ["the storage pool cannot limit the disk of an account (a btrfs or ZFS pool can)"]
    return []


def _code_archive(dest: Path) -> None:
    """The host's own code (what it runs now) as a tar: what the account installs."""
    code = config.CODE
    if (code / ".git").exists():
        ls = subprocess.run(["git", "-C", str(code), "ls-files", "-z", "-co", "--exclude-standard"],
                            capture_output=True, timeout=120)
        if ls.returncode == 0:
            files = [f for f in ls.stdout.split(b"\0") if f and not f.startswith(b"web/node_modules")
                     and (code / f.decode("utf-8", "surrogateescape")).exists()]
            r = subprocess.run(["tar", "--null", "-cf", str(dest), "-C", str(code), "-T", "-"],
                               input=b"\0".join(files) + b"\0", capture_output=True, timeout=600)
            if r.returncode == 0:
                return
    r = subprocess.run(["tar", "-cf", str(dest), "-C", str(code), "--exclude=./.git", "--exclude=./server/.venv",
                        "--exclude=./web/node_modules", "--exclude=__pycache__", "."], capture_output=True, timeout=600)
    if r.returncode != 0:
        raise HubError("cannot pack the code of this Harness: " + r.stderr.decode("utf-8", "replace")[-200:], "pack_failed", 500)


def _push_code(name: str, log) -> None:
    tmp = root() / "tmp"
    tmp.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=tmp, suffix=".tar") as f:
        _code_archive(Path(f.name))
        with open(f.name, "rb") as src:
            code, _, _ = incus.exec_(name, ["sh", "-c", "rm -rf /root/hm-src && mkdir -p /root/hm-src && tar -xf - -C /root/hm-src"],
                                     stdin=src, stdout=log, timeout=900)
    if code != 0:
        raise HubError("cannot copy the code into the account's container (see its log)", "push_failed", 500)


def _install(name: str, log, first: bool = False) -> None:
    """install.sh inside the container. `first` (the creation): the account starts in the host's time zone; an update
    passes none, so the account keeps its own (and install.sh keeps its voice setting on a re-run)."""
    cfg = config.load_config()
    env = {"SOURCE_DIR": "/root/hm-src", "ACCESS": "local", "ASSUME_YES": "1", "FIREWALL": "0", "SSH_HARDEN": "0",
           "PORT": str(INNER_PORT), "DEBIAN_FRONTEND": "noninteractive", "HOME": "/root"}
    if first and cfg.get("timezone"):
        env["TIMEZONE"] = str(cfg["timezone"])
    code, _, _ = incus.exec_(name, ["bash", "/root/hm-src/install.sh"], env=env, stdout=log, timeout=INSTALL_TIMEOUT)
    if code != 0:
        raise HubError("the installation inside the account's container failed (see its log)", "install_failed", 500)


def _wait_network(name: str, log, tries: int = 45) -> None:
    for _ in range(tries):
        if incus.exec_(name, ["sh", "-c", "getent hosts github.com >/dev/null && test -d /run/systemd/system"], timeout=30)[0] == 0:
            return
        time.sleep(0 if os.environ.get("MAXXING_HUB_NOWAIT") else 2)
    log.write(b"[hub] the container has no network after 90 s\n")
    raise HubError("the account's container gets no network (firewall of the host? `maxxing hub check`)", "no_network", 500)


def _apply_doc(name: str, doc: dict) -> None:
    code, out, err = incus.exec_(name, ["maxxing", "managed", "apply"], input=json.dumps(doc), timeout=120,
                                 env={"HOME": "/root"})
    if code != 0:
        raise HubError("the account refused the organization's rules: " + (err or out).strip()[-200:], "apply_failed", 500)


def _route(a: dict, o: dict) -> None:
    from ..infra import caddy
    site = f"account-{a['id']}"
    with contextlib.suppress(caddy.CaddyError):
        caddy.remove_site(site)
    try:
        caddy.add_site(site, port=a["port"], host=host_of(a["id"], o), kind="account")
    except caddy.CaddyError as e:
        raise HubError(f"cannot publish {host_of(a['id'], o)}: {e}", "route_failed", 500) from None


def _unroute(aid: str) -> None:
    from ..infra import caddy
    with contextlib.suppress(caddy.CaddyError):
        caddy.remove_site(f"account-{aid}")


def _owned(a: dict, name: str) -> bool:
    """Is the container `name` the one this account launched (its `tag` in MARK)? An account recorded before the mark
    existed (no `tag`) takes the container of its name, as it always did."""
    return not a.get("tag") or incus.get_config(name, MARK) == a["tag"]


def provision(aid: str) -> dict:
    """Builds (or finishes building) an account: container, Harness inside, rules, address. Every step can be run
    again; the status says where it stopped."""
    a = account(aid)
    if a["status"] not in ("creating", "error"):
        raise HubError(f"{aid} is built already (suspend / resume, or update the accounts)", "not_failed", 409)
    o = org()
    name = container(aid)
    pend = root() / "pending" / f"{aid}.json"
    step = "container"
    with _busy(aid), open(log_path(aid), "ab") as log:
        def say(s: str) -> None:
            nonlocal step
            step = s
            _edit(aid, status="creating", step=s, error="")
            log.write(f"\n[hub] {time.strftime('%Y-%m-%d %H:%M:%S')} {s}\n".encode())
            log.flush()
        try:
            say("container")
            if not incus.exists(name):
                incus.launch(name, o["image"], {**_settings(a), **({MARK: a["tag"]} if a.get("tag") else {})})
            else:
                if not _owned(a, name):
                    raise HubError(f"a container {name} that this account did not create is already there: remove or "
                                   f"rename it (incus delete / incus rename), then Retry", "container_taken", 409)
                incus.set_config(name, _settings(a))
                with contextlib.suppress(IncusError):
                    incus.start(name)
            for note in apply_limits(a):
                log.write(f"[hub] note: {note}\n".encode())
            say("network")
            _wait_network(name, log)
            say("code")
            _push_code(name, log)
            say("install")
            _install(name, log, first=True)
            say("rules")
            a, o = account(aid), org()          # changed by the administrator during the minutes of the install
            _share(name, o["share"])
            pw = (config.read_json(pend, {}) or {}).get("password") if pend.exists() else None
            _apply_doc(name, document(a, o, pw))
            pend.unlink(missing_ok=True)
            say("address")
            incus.set_proxy(name, "ui", a["port"], INNER_PORT)
            _route(a, o)
            a = _edit(aid, status="running", step="done", error="", version=__version__)
            log.write(b"[hub] done\n")
            journal("created", aid)
        except Exception as e:      # noqa: BLE001 - whatever stops it (a timeout, a full disk): status `error`, Retry
            with contextlib.suppress(HubError):
                _edit(aid, status="error", step=step, error=str(e)[:300])
            log.write(f"[hub] failed at {step}: {e}\n".encode())
            raise HubError(str(e), getattr(e, "code", "failed"), 500) from None
    return a


def resume_creations() -> list[str]:
    """At the start of the server: an account left in `creating` (the server restarted, or the creation could not
    start) is built again. A creation still running is not doubled (its systemd unit, and `_busy`)."""
    out = []
    for a in accounts():
        if a["status"] == "creating":
            with contextlib.suppress(HubError, OSError, subprocess.SubprocessError):
                spawn_provision(a["id"])
                out.append(a["id"])
    return out


def spawn_provision(aid: str) -> None:
    """`maxxing hub provision <id>` apart from the server (minutes of work that must outlive a restart)."""
    from ..crons import maxxing_bin
    if os.environ.get("MAXXING_SPAWN") == "direct":
        subprocess.Popen([sys.executable, "-m", "maxxing", "hub", "provision", aid], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return
    r = subprocess.run(["systemd-run", "--collect", "--quiet", "--unit", f"maxxing-hub-{aid}", maxxing_bin(), "hub",
                        "provision", aid], capture_output=True, text=True, timeout=15)
    if r.returncode != 0 and "exists" not in r.stderr.lower():
        raise HubError("cannot start the creation: " + r.stderr.strip()[:200], "spawn_failed", 502)


# ---- living accounts ----------------------------------------------------------------------------------------
def sync(aid: str, password: str | None = None) -> None:
    """Tells a running account the organization's rules again (and a new password when given)."""
    a = account(aid)
    if a["status"] != "running":
        if password:
            raise HubError("the account is not running: start it first", "not_running", 409)
        return
    _apply_doc(container(aid), document(a, None, password))


def sync_all() -> dict[str, str]:
    """After a change of the organization: the shared folder plugged in or taken out, then the rules.
    {account: "" or the error}."""
    out = {}
    failed = share_all()
    for a in accounts():
        if a["status"] == "running":
            try:
                sync(a["id"])
                out[a["id"]] = failed.pop(a["id"], "")
            except (HubError, IncusError) as e:
                out[a["id"]] = str(e)
    return {**out, **failed}


def set_password(aid: str, password: str) -> None:
    sync(aid, _check_password(password))
    journal("password", aid)


def suspend(aid: str) -> dict:
    a = account(aid)
    if a["status"] not in ("running", "stopped"):
        raise HubError("this account is not built yet", "not_ready", 409)
    incus.set_config(container(aid), {"boot.autostart": "false"})
    incus.stop(container(aid))
    journal("suspend", aid)
    return _edit(aid, status="stopped")


def resume(aid: str) -> dict:
    a = account(aid)
    if a["status"] not in ("running", "stopped"):
        raise HubError("this account is not built yet", "not_ready", 409)
    incus.set_config(container(aid), {"boot.autostart": "true"})
    incus.start(container(aid))                # a container that cannot start is said, not recorded as running
    journal("resume", aid)
    a = _edit(aid, status="running")
    with contextlib.suppress(HubError, IncusError):
        for _ in range(20):                    # the service inside needs a moment before it takes the rules
            if incus.exec_(container(aid), ["maxxing", "managed", "status"], timeout=20, env={"HOME": "/root"})[0] == 0:
                break
            time.sleep(0 if os.environ.get("MAXXING_HUB_NOWAIT") else 1)
        sync(aid)
    return a


def delete(aid: str) -> None:
    """The account, its container and everything inside are gone for good."""
    a = account(aid)
    name = container(aid)
    with _busy(aid):
        if incus.installed():
            # exists() raises when Incus does not answer, and so does delete(): the account then stays listed
            if incus.exists(name):
                if _owned(a, name):
                    incus.delete(name)
                else:
                    journal("delete", aid, f"{name} kept: not the container of this account")
        elif a["status"] in ("running", "stopped"):
            raise HubError("Incus is not installed: the container of this account cannot be deleted", "no_incus", 409)
        _unroute(aid)
        with _locked():
            _save([a for a in _raw_accounts() if a["id"] != aid])
    (root() / "pending" / f"{aid}.json").unlink(missing_ok=True)
    log_path(aid).unlink(missing_ok=True)
    journal("delete", aid)


def enter_url(aid: str) -> str:
    """A link that opens the account signed in, for one minute and once; written in the journal, and the account's
    owner is told in their notifications."""
    a = account(aid)
    if a["status"] != "running":
        raise HubError("the account is not running", "not_running", 409)
    journal("enter", aid)
    return f"{url_of(aid)}/api/managed/enter?t={managed.sign_enter(a['enter_key'])}"


def log_tail(aid: str, lines: int = 60) -> str:
    f = log_path(aid)
    if not f.exists():
        return ""
    with open(f, "rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - 16384))
        return "\n".join(fh.read().decode("utf-8", "replace").splitlines()[-lines:])


# ---- updates ------------------------------------------------------------------------------------------------
def update_account(aid: str) -> dict:
    """The account gets the host's current code. A snapshot is taken before; a failed installation, or a Harness
    that does not answer after it, puts the snapshot back."""
    a = account(aid)
    if a["status"] != "running":
        return {"account": aid, "ok": False, "skipped": True, "message": "not running"}
    name = container(aid)
    with _busy(aid), open(log_path(aid), "ab") as log:
        log.write(f"\n[hub] {time.strftime('%Y-%m-%d %H:%M:%S')} update to {__version__}\n".encode())
        log.flush()
        # the account's Harness is stopped first: nothing new is written in it during the update, so putting the
        # snapshot back after a failure loses nothing (install.sh starts it again; so does the restore)
        incus.exec_(name, ["systemctl", "stop", SERVICE], timeout=120, stdout=log)
        try:
            incus.snapshot(name, SNAPSHOT)
        except IncusError as e:
            incus.exec_(name, ["systemctl", "start", SERVICE], timeout=120, stdout=log)
            log.write(f"[hub] no snapshot, nothing changed: {e}\n".encode())
            journal("update_failed", aid, str(e))
            return {"account": aid, "ok": False, "message": str(e)}
        try:
            _push_code(name, log)
            _install(name, log)
            if incus.exec_(name, ["maxxing", "managed", "status"], timeout=60, env={"HOME": "/root"})[0] != 0:
                raise HubError("Harness does not answer after the update", "unhealthy", 500)
            _apply_doc(name, document(account(aid)))
        except Exception as e:      # noqa: BLE001 - whatever stopped it, the snapshot goes back
            log.write(f"[hub] update failed: {e} - putting the snapshot back\n".encode())
            for back in (incus.restore, incus.start):      # each on its own: a restore that fails must not skip the start
                try:
                    back(name, SNAPSHOT) if back is incus.restore else back(name)
                except IncusError as e2:
                    log.write(f"[hub] {back.__name__}: {e2}\n".encode())
            # a failed restore leaves the container running with the service stopped before the snapshot
            incus.exec_(name, ["systemctl", "start", SERVICE], timeout=120, stdout=log)
            journal("update_failed", aid, str(e))
            return {"account": aid, "ok": False, "message": str(e)}
    _edit(aid, version=__version__)
    journal("updated", aid, __version__)
    return {"account": aid, "ok": True, "message": __version__}


def update_all() -> list[dict]:
    """One account after the other: a broken version stops at the first account it breaks."""
    out = []
    for a in accounts():
        r = update_account(a["id"])
        out.append(r)
        if not r["ok"] and not r.get("skipped"):
            break
    return out


def spawn_update() -> None:
    from ..crons import maxxing_bin
    if os.environ.get("MAXXING_SPAWN") == "direct":
        subprocess.Popen([sys.executable, "-m", "maxxing", "hub", "update"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return
    r = subprocess.run(["systemd-run", "--collect", "--quiet", "--unit", "maxxing-hub-update", maxxing_bin(), "hub",
                        "update"], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        code = "update_running" if "exists" in r.stderr.lower() else "spawn_failed"
        raise HubError("an update of the accounts is already running" if code == "update_running"
                       else r.stderr.strip()[:200], code, 409 if code == "update_running" else 502)


# ---- what the page shows ------------------------------------------------------------------------------------
def host() -> dict:
    mem = 0
    with contextlib.suppress(OSError, ValueError):
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                mem = int(line.split()[1]) * 1024
    du = shutil.disk_usage(str(config.STATE))
    return {"cpus": os.cpu_count() or 1, "memory": mem, "disk_total": du.total, "disk_free": du.free}


def _memory(name: str, fallback: int) -> int:
    """What the programs of a container hold, without the file cache the kernel gives back on demand (Incus counts
    it: an idle account would look three quarters full). From the container's cgroup; Incus's number without it."""
    cg = Path(os.environ.get("MAXXING_CGROUP_ROOT", "/sys/fs/cgroup")) / f"lxc.payload.{name}"
    try:
        cur = int((cg / "memory.current").read_text())
        stat = dict(line.split()[:2] for line in (cg / "memory.stat").read_text().splitlines() if line)
        return max(0, cur - int(stat.get("inactive_file", 0)) - int(stat.get("active_file", 0)))
    except (OSError, ValueError):
        return fallback


def check() -> dict:
    """Is this server ready for accounts? {ready, incus, version, pool, network, domain, caddy, problems: [codes]}."""
    from ..infra import caddy
    problems = []
    ver = incus.version() if incus.installed() else ""
    pools = incus.pools() if ver else []
    nets = [n for n in (incus.networks() if ver else []) if n.get("managed")]
    pool = next(({"name": p.get("name"), "driver": p.get("driver")} for p in pools), None)
    o = org()
    if managed.active():
        problems.append("managed")
    if not ver:
        problems.append("no_incus")
    elif not pool:
        problems.append("no_pool")
    elif not nets:
        problems.append("no_network")
    if pool and pool["driver"] == "dir":
        problems.append("no_disk_quota")
    if not o["domain"]:
        problems.append("no_domain")
    if not caddy.caddyfile().exists():
        problems.append("no_caddy")
    blocking = [p for p in problems if p != "no_disk_quota"]
    return {"ready": not blocking, "incus": bool(ver), "version": ver, "pool": pool, "network": bool(nets),
            "domain": o["domain"], "problems": problems}


def _resolve(name: str) -> list[str]:
    import socket
    try:
        return sorted({i[4][0] for i in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)})
    except (OSError, UnicodeError):
        return []


def dns(resolve=None) -> dict:
    """Does the wildcard record of the accounts' domain reach this server? Any name under the domain must give one
    of the addresses of this Harness's own name. {domain, record, ok, found, expected}; `ok` is None when it cannot
    be told (no domain yet, or this Harness has no public name that resolves)."""
    from urllib.parse import urlsplit
    resolve = resolve or _resolve
    domain = org()["domain"]
    own = urlsplit(config.load_config().get("public_url") or "").hostname or ""
    out: dict = {"domain": domain, "record": f"*.{domain}" if domain else "", "ok": None, "found": [], "expected": []}
    if not domain:
        return out
    out["expected"] = resolve(own) if own else []
    out["found"] = resolve(f"hub-check-{secrets.token_hex(3)}.{domain}")
    if out["expected"]:
        out["ok"] = bool(set(out["found"]) & set(out["expected"]))
    elif not out["found"]:
        out["ok"] = False
    return out


def status() -> dict:
    """Everything the Accounts page shows."""
    o = org()
    live = incus.instances() if incus.installed() else {}
    now = time.time()
    rows = []
    for a in accounts():
        row = shown(a, o)
        st = live.get(container(a["id"]))
        if st:
            prev = _cpu_seen.get(row["container"])
            cpu = None
            if prev and now - prev[0] >= 1 and st["cpu_ns"] >= prev[1]:
                cpu = round((st["cpu_ns"] - prev[1]) / ((now - prev[0]) * 1e9) * 100, 1)
            if not prev or now - prev[0] >= 1:
                _cpu_seen[row["container"]] = (now, st["cpu_ns"])
            row["live"] = {"state": st["status"], "memory": _memory(row["container"], st["memory"]), "disk": st["disk"], "cpu_pct": cpu,
                           "processes": st["processes"]}
            if a["status"] == "running" and st["status"] != "running":
                row["status"] = "stopped"
        else:
            row["live"] = None
        rows.append(row)
    return {"on": True, "version": __version__, "org": o, "check": check(), "host": host(), "accounts": rows,
            "share": share_status(o),
            "features": list(managed.FEATURES)}


# ---- preparing the server -----------------------------------------------------------------------------------
PRESEED = """networks:
- name: incusbr0
  type: bridge
  config:
    ipv4.address: auto
    ipv4.nat: "true"
    ipv6.address: none
storage_pools:
- name: default
  driver: {driver}
{pool_config}profiles:
- name: default
  devices:
    root:
      path: /
      pool: default
      type: disk
    eth0:
      name: eth0
      network: incusbr0
      type: nic
"""


def setup(pool_gb: int = 0, driver: str = "btrfs", run=subprocess.run) -> list[str]:
    """Installs Incus (apt) and gives it a network and a storage pool, when they are missing. `pool_gb`: the size of
    the pool file (0 = half of the free disk, 10 to 200 GB). Returns what was done, line by line."""
    done = []
    if driver not in ("btrfs", "dir"):
        raise HubError("the pool is btrfs (disk limits, light copies) or dir (a plain folder)", "invalid_driver")
    if not incus.installed():
        if not shutil.which("apt-get"):
            raise HubError("install Incus with the package manager of this system, then run this again", "no_apt", 409)
        env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
        pkgs = ["incus"] + (["btrfs-progs"] if driver == "btrfs" else [])
        r = run(["apt-get", "install", "-y", *pkgs], capture_output=True, text=True, timeout=900, env=env)
        if r.returncode != 0:
            raise HubError("apt-get install incus failed: " + (r.stderr or "").strip()[-300:], "install_failed", 500)
        done.append("Incus installed")
    if not incus.pools():                       # a new Incus: network, pool and profile in one preseed
        if not pool_gb:
            pool_gb = max(10, min(200, shutil.disk_usage("/var/lib").free // 2 // 2**30))
        # the pool file is sparse (it takes room as the accounts fill it), but it must be able to grow to its size
        if driver == "btrfs" and shutil.disk_usage("/var/lib").free < (pool_gb + 2) * 2**30:
            raise HubError(f"not enough free disk for a {pool_gb} GB pool: free some space or give --pool-gb", "no_space", 409)
        conf = f"  config:\n    size: {pool_gb}GiB\n" if driver == "btrfs" else ""
        incus.ok(["admin", "init", "--preseed"], input=PRESEED.format(driver=driver, pool_config=conf), timeout=300)
        done.append(f"network incusbr0 and storage pool ({driver}" + (f", {pool_gb} GB)" if driver == "btrfs" else ")"))
    elif not [n for n in incus.networks() if n.get("managed")]:
        # a pool already there (Incus set up for something else) but no network of its own: the bridge alone, and
        # the default profile's network card (kept when the profile has one)
        incus.ok(["network", "create", "incusbr0", "ipv4.address=auto", "ipv4.nat=true", "ipv6.address=none"], timeout=120)
        code, out, err = incus.run(["profile", "device", "add", "default", "eth0", "nic", "network=incusbr0", "name=eth0"],
                                   timeout=60)
        if code != 0 and "already exists" not in (err + out).lower():
            raise incus.IncusError((err or out).strip()[-300:] or "cannot add the network to the default profile")
        done.append("network incusbr0")
    if shutil.which("ufw") and "Status: active" in (run(["ufw", "status"], capture_output=True, text=True, timeout=30).stdout or ""):
        for rule in (["allow", "in", "on", "incusbr0"], ["route", "allow", "in", "on", "incusbr0"],
                     ["route", "allow", "out", "on", "incusbr0"]):
            run(["ufw", *rule], capture_output=True, text=True, timeout=30)
        done.append("firewall: the accounts' network (incusbr0) allowed")
    return done or ["nothing to do: Incus, its network and its storage pool are there"]
