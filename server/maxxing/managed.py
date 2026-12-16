"""Managed mode: this Harness is one account of an organization's Hub (maxxing/hub, Settings -> Features -> Accounts
on the host). It runs in its own system container and is a full Harness; the Hub only decides a few things from the
outside, written here by `maxxing managed apply` (the Hub runs it inside the container, the document on stdin):

    <state>/managed.json   {v, org, account, display, hub_url, enter_key, features: {key: {value, locked}},
                            keys: [names], claude: "api_key" | "token" | None, brand: {name, logo, logo_dark, theme}}

- **features**: a locked feature has the Hub's value and Settings refuses to change it (`locked()`, `guard()`);
- **keys**: organization keys, put in the vault by the Hub, read-only here (`org_key()`);
- **claude**: the organization's Claude connection (an API key, or the administrator's own token) when the
  administrator gave it to this account; taken back, the account's own sign-in is asked for again;
- **brand**: the organization's product name and logo (files in <state>/brand/), shown instead of the Harness ones;
- **share**: the folder shared with the other accounts and the administrator (the path it has here, or None): the
  Hub plugs it in from outside; here it is only known (`share_path()`: said to the sessions, hidden from sandboxed
  agents, left out of the backup);
- **updates**: made by the Hub for every account (the Update button and the automatic update are off);
- **enter**: the administrator opens this account with a link signed by `enter_key` (60 s, once), and the owner of
  the account is told in the notifications.

These are rules of the organization, not a security wall: the owner of an account is root in its container. What
the host enforces from outside (processor, memory, disk, network address) cannot be changed from here.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from . import config

# the features a Hub may decide (Settings -> Features); `code_mode` is the terminal of the sessions
FEATURES = ("agents_page", "tasks_page", "git_page", "infra_page", "team_page", "mail_page", "browser_feature",
            "devices_feature", "local_models_feature", "jarvis_feature", "code_mode")
ENTER_TTL = 60
LOGO_MAX = 512 * 1024
LOGO_TYPES = {"png": "image/png", "svg": "image/svg+xml", "webp": "image/webp", "jpg": "image/jpeg"}
_NAME = re.compile(r"^[^\x00-\x1f\x7f<>]{1,40}\Z")
_ID = re.compile(r"^[a-z][a-z0-9-]{1,30}\Z")
_used: dict[str, float] = {}            # nonces of the entry links already used (until they expire)
_used_lock = threading.Lock()


class ManagedError(Exception):
    def __init__(self, message: str, code: str = "invalid"):
        super().__init__(message)
        self.code = code


def path() -> Path:
    return config.STATE / "managed.json"


def brand_dir() -> Path:
    return config.STATE / "brand"


def load() -> dict | None:
    """The Hub's document, or None on an installation of its own (the usual case: one stat, no read)."""
    p = path()
    if not p.exists():
        return None
    d = config.read_json(p, None)
    return d if isinstance(d, dict) and d.get("account") else None


def active() -> bool:
    return load() is not None


def locked(doc: dict | None = None) -> dict[str, bool]:
    """{feature: value} of the features the Hub decides for this account."""
    doc = load() if doc is None else doc
    feats = (doc or {}).get("features")
    out = {}
    for k, v in (feats if isinstance(feats, dict) else {}).items():
        if k in FEATURES and isinstance(v, dict) and v.get("locked"):
            out[k] = bool(v.get("value"))
    return out


def guard(changes: dict) -> None:
    """Refuses a change of a setting the Hub decides (Settings, the terminal switch)."""
    lk = locked()
    for k, v in changes.items():
        if k in lk and bool(v) != lk[k]:
            raise ManagedError("Your organization decides this setting", "managed")


def share_path() -> Path | None:
    """The folder shared between the accounts of an organization and its administrator, on either side: an account
    (the Hub's document) or the host (the organization's switch). None without one. Never raises."""
    try:
        doc = load()
        if doc:
            s = doc.get("share")
            return Path(s) if isinstance(s, str) and s.startswith("/") else None
        if config.load_config().get("accounts_feature"):
            from . import hub
            return hub.share_dir() if hub.share_on() else None
    except Exception:  # noqa: BLE001 - asked at every turn and by the backup
        pass
    return None


def org_keys() -> list[str]:
    keys = (load() or {}).get("keys")
    return [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []


def org_key(name: str) -> bool:
    return name in org_keys()


def public() -> dict | None:
    """What the interface may know (also before sign-in: the brand of the sign-in page). Never a key."""
    doc = load()
    if not doc:
        return None
    brand = doc.get("brand") if isinstance(doc.get("brand"), dict) else {}
    return {"org": doc.get("org") or "", "account": doc["account"], "display": doc.get("display") or "",
            "locked": locked(doc), "keys": org_keys(), "claude": doc.get("claude") or None, "updates": "hub",
            "share": doc.get("share") or None,
            "brand": {"name": brand.get("name") or "", "logo": bool(logo_file(False)),
                      "logo_dark": bool(logo_file(True)), "rev": brand.get("rev") or ""}}


def brand() -> dict | None:
    """The product name and logo shown instead of the Harness ones (also on the sign-in page): the organization's,
    on an account and on the Hub's own Harness; None without one."""
    doc = load()
    if doc:
        b = doc.get("brand") if isinstance(doc.get("brand"), dict) else {}
        out = {"name": b.get("name") or "", "logo": bool(logo_file(False)), "logo_dark": bool(logo_file(True)),
               "rev": b.get("rev") or ""}
    elif config.load_config().get("accounts_feature"):
        from . import hub
        b = hub.org()["brand"]
        f = hub.logo_file(False)
        out = {"name": b["name"], "logo": b["logo"], "logo_dark": b["logo_dark"],
               "rev": str(int(f[0].stat().st_mtime)) if f else ""}
    else:
        return None
    return out if out["name"] or out["logo"] else None


def brand_logo(dark: bool = False) -> tuple[Path, str] | None:
    if load():
        return logo_file(dark)
    if config.load_config().get("accounts_feature"):
        from . import hub
        return hub.logo_file(dark)
    return None


def logo_file(dark: bool = False) -> tuple[Path, str] | None:
    """(file, media type) of the organization's logo; the dark one falls back to the light one."""
    d = brand_dir()
    for stem in (("logo_dark", "logo") if dark else ("logo",)):
        for ext, mime in LOGO_TYPES.items():
            f = d / f"{stem}.{ext}"
            if f.is_file():
                return f, mime
    return None


# ---- what the Hub writes --------------------------------------------------------------------------------
def _image(raw: Any) -> tuple[str, bytes] | None:
    """{"type": "png", "data": <base64>} -> (extension, bytes); None for anything else."""
    if not isinstance(raw, dict) or raw.get("type") not in LOGO_TYPES or not isinstance(raw.get("data"), str):
        return None
    try:
        data = base64.b64decode(raw["data"], validate=True)
    except ValueError:
        return None
    return (raw["type"], data) if 0 < len(data) <= LOGO_MAX else None


def _write_brand(brand: dict) -> dict:
    d = brand_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o755)
    for stem in ("logo", "logo_dark"):
        img = _image(brand.get(stem))
        for old in d.glob(f"{stem}.*"):
            old.unlink()
        if img:
            f = d / f"{stem}.{img[0]}"
            tmp = f.with_name(f.name + ".tmp")
            tmp.write_bytes(img[1])
            os.replace(tmp, f)
    name = brand.get("name") if isinstance(brand.get("name"), str) and _NAME.match(brand.get("name") or "") else ""
    return {"name": name, "rev": secrets.token_hex(4)}


def _apply_keys(new: dict[str, str], old: list[str]) -> list[str]:
    """The organization's keys into the vault. `old`: the names the Hub put there last time - only those are replaced
    or removed: a key of the account's own with the same name is never touched (it is left out of the list)."""
    from . import vault
    for name in old:
        if name not in new:
            with contextlib.suppress(vault.VaultError):
                vault.delete(name)
    done = []
    for name, value in new.items():
        if name not in old and vault.get(name) is not None:
            continue                    # the account's own key of that name: kept
        try:
            vault.put(name, value, note="Organization key (set by your administrator)", expose=True)
            done.append(name)
        except vault.VaultError:
            continue                    # a name this vault refuses (a secret file of that name): left out
    return done


CLAUDE_SECRETS = ("anthropic_api_key", "claude_oauth_token")
OWN_CLAUDE = "managed_own_claude"       # the account's own Claude key / token, set aside while it has the organization's


def _apply_claude(cl: Any, had: str | None) -> str | None:
    """The organization's Claude connection: put in place, or taken back when the account had it from the Hub. The
    account's own key or token is set aside when the organization's comes, and put back when it goes."""
    if isinstance(cl, dict) and cl.get("kind") in ("api_key", "token") and isinstance(cl.get("value"), str) and cl["value"]:
        new = ({"anthropic_api_key": cl["value"], "claude_oauth_token": None} if cl["kind"] == "api_key"
               else {"claude_oauth_token": cl["value"], "anthropic_api_key": None})
        if not had:
            s = config.load_secrets()
            own = {k: s[k] for k in CLAUDE_SECRETS if isinstance(s.get(k), str) and s[k]}
            new[OWN_CLAUDE] = own or None
        config.set_secrets(new)
        return cl["kind"]
    if had:
        own = config.load_secrets().get(OWN_CLAUDE)
        own = own if isinstance(own, dict) else {}
        config.set_secrets({**{k: own.get(k) if isinstance(own.get(k), str) else None for k in CLAUDE_SECRETS},
                            OWN_CLAUDE: None})
    return None


def apply(doc: dict) -> dict:
    """Everything the Hub decides for this account, in one go (idempotent). Returns {ok, account, notes}."""
    if not isinstance(doc, dict) or not _ID.match(str(doc.get("account") or "")):
        raise ManagedError("not a Hub document (no account)")
    key = doc.get("enter_key")
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ManagedError("not a Hub document (no entry key)")
    old = load() or {}
    notes: list[str] = []
    feats = {}
    for k, v in (doc.get("features") if isinstance(doc.get("features"), dict) else {}).items():
        if k in FEATURES and isinstance(v, dict):
            feats[k] = {"value": bool(v.get("value")), "locked": bool(v.get("locked"))}
    forced = {k: v["value"] for k, v in feats.items() if v["locked"]}
    changes: dict[str, Any] = dict(forced)
    url = doc.get("public_url")
    if isinstance(url, str) and re.match(r"^https?://[a-z0-9.-]+(:\d+)?\Z", url):
        changes["public_url"] = url
    if changes:
        cfg = config.load_config()
        changes = {k: v for k, v in changes.items() if cfg.get(k) != v}
        if changes:
            config.update_config(**changes)
    if isinstance(doc.get("password"), str) and doc["password"]:
        if len(doc["password"]) < 8:
            raise ManagedError("the password must be at least 8 characters", "weak_password")
        from . import security
        security.set_password(doc["password"])
        security.clear_setup_token()
        notes.append("password set")
    keys = doc.get("keys") if isinstance(doc.get("keys"), dict) else {}
    keys = {k: v for k, v in keys.items() if isinstance(k, str) and isinstance(v, str) and v}
    names = _apply_keys(keys, [k for k in (old.get("keys") or []) if isinstance(k, str)])
    if [k for k in keys if k not in names]:
        notes.append("organization keys not given (the account has a key of that name): "
                     + ", ".join(k for k in keys if k not in names))
    claude = _apply_claude(doc.get("claude"), old.get("claude"))
    brand = _write_brand(doc.get("brand") if isinstance(doc.get("brand"), dict) else {})
    share = doc.get("share")
    share = share if isinstance(share, str) and re.fullmatch(r"/[^\x00-\x1f\x7f]{1,200}", share) else None
    out = {"v": 1, "org": str(doc.get("org") or "")[:60], "account": doc["account"], "share": share,
           "display": str(doc.get("display") or "")[:60], "hub_url": str(doc.get("hub_url") or "")[:200],
           "enter_key": key, "features": feats, "keys": names, "claude": claude, "brand": brand,
           "applied_at": int(time.time())}
    config.write_json(path(), out, mode=0o600)
    if forced.get("code_mode") is False:
        notes.append("terminal off")
    return {"ok": True, "account": doc["account"], "notes": notes}


def release() -> bool:
    """Back to an installation of its own (the Hub lets the account go): rules and brand dropped, organization keys
    and connection removed; the workspace, the sessions and the account's own keys stay."""
    old = load()
    if not old:
        return False
    _apply_keys({}, [k for k in (old.get("keys") or []) if isinstance(k, str)])
    _apply_claude(None, old.get("claude"))
    for f in brand_dir().glob("logo*"):
        f.unlink()
    path().unlink(missing_ok=True)
    return True


# ---- the administrator's entry link ------------------------------------------------------------------------
def sign_enter(key: str, now: float | None = None) -> str:
    """The token of an entry link (made by the Hub with the account's key)."""
    exp = int((time.time() if now is None else now) + ENTER_TTL)
    body = f"{exp}.{secrets.token_urlsafe(12)}"
    mac = hmac.new(bytes.fromhex(key), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def check_enter(token: str) -> bool:
    """True once for a fresh token signed with this account's key."""
    doc = load()
    parts = (token or "").split(".")
    key = doc.get("enter_key") if doc else None
    # an odd token or a hand-written managed.json is a refusal, never an error (the route needs no sign-in)
    if (not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key) or len(parts) != 3
            or not re.fullmatch(r"[0-9]{1,12}", parts[0]) or not re.fullmatch(r"[0-9a-f]{64}", parts[2])):
        return False
    body = f"{parts[0]}.{parts[1]}"
    want = hmac.new(bytes.fromhex(key), body.encode(), hashlib.sha256).hexdigest()
    now = time.time()
    if not hmac.compare_digest(want, parts[2]) or int(parts[0]) < now:
        return False
    with _used_lock:
        for n in [n for n, t in _used.items() if t < now]:
            del _used[n]
        if parts[1] in _used:
            return False
        _used[parts[1]] = float(parts[0])
    return True
