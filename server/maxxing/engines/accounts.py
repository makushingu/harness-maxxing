"""Several subscription accounts per engine (Settings -> Providers): the neutral store and the switch.

An engine module that can hold several sign-ins gives (docs/dev/ENGINES.md, "Accounts"; contract.py, optional hooks):
    account_capture() -> dict | None      the live subscription credential, None when not signed in with one
    account_apply(cred) -> None           make `cred` THE live credential (and nothing else)
    account_same(a, b) -> bool            optional: the same person? (default: equal credentials)
    account_clear() -> None               optional: sign out (the last account was removed)
This file knows none of their formats: a credential is an opaque dict, kept in secrets.json (0600, never in the
config, never in a backup: backup.py denies secrets.json) under `engine_accounts`:

    {engine id: {"active": id, "items": [{id, label, added, cred, limited_until}], "pending": {label, until}?}}

The config key `account_auto_switch` (off by default) lets a turn that ends on a usage limit run again, once, under
another account (`on_limit`, called by the turn runner for sessions, agents and scheduled jobs alike).

Stdlib + config only: imported by the turn runner. Nothing here ever logs, returns or raises a credential.
"""
from __future__ import annotations

import logging
import os
import re
import secrets as _secrets
import time

from maxxing import config

log = logging.getLogger("maxxing.engines.accounts")

KEY = "engine_accounts"
PENDING_TTL_S = 900                    # "Add an account": the next sign-in within this long is a NEW account
LIMIT_FALLBACK_S = 3600                # a usage limit whose reset is unknown: the account is skipped for an hour
LABEL_MAX = 40
_lock = config.ProcessLock("accounts")


class AccountError(ValueError):
    """`code` for the API: bad_engine | not_found | invalid."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ---- the engine's side ---------------------------------------------------------------------------------------------
def _mod(engine: str):
    from maxxing import engines
    return engines.module(engine)


def supported(engine: str) -> bool:
    mod = _mod(engine)
    return mod is not None and callable(getattr(mod, "account_capture", None)) \
        and callable(getattr(mod, "account_apply", None))


def _need(engine: str):
    if not supported(engine):
        raise AccountError("bad_engine", "This engine has no accounts")
    return _mod(engine)


def _capture(mod) -> dict | None:
    try:
        cred = mod.account_capture()
    except Exception:  # noqa: BLE001 - a damaged credential file never breaks a turn; no detail (it could hold it)
        log.warning("account_capture failed")
        return None
    return cred if isinstance(cred, dict) and cred else None


def _same(mod, a: dict, b: dict) -> bool:
    fn = getattr(mod, "account_same", None)
    if fn is not None:
        try:
            if fn(a, b):
                return True
        except Exception:  # noqa: BLE001
            pass
    return a == b


def write_private(path, text: str) -> None:
    """Atomic write, mode 0600 (a credential file of an engine)."""
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# ---- the store -----------------------------------------------------------------------------------------------------
def _all() -> dict:
    v = config.load_secrets().get(KEY)
    return v if isinstance(v, dict) else {}


def _rec(engine: str) -> dict:
    r = _all().get(engine)
    if not isinstance(r, dict):
        return {"active": "", "items": []}
    items = [i for i in r.get("items") or [] if isinstance(i, dict) and i.get("id") and isinstance(i.get("cred"), dict)]
    out = {**r, "items": items, "active": str(r.get("active") or "")}
    if out["active"] not in {i["id"] for i in items}:
        out["active"] = items[0]["id"] if items else ""
    return out


def _save(engine: str, rec: dict) -> None:
    allr = dict(_all())
    if rec.get("items"):
        if not rec.get("pending"):
            rec.pop("pending", None)
        allr[engine] = rec
    else:
        allr.pop(engine, None)
    config.set_secret(KEY, allr or None)


def _item(rec: dict, aid: str) -> dict | None:
    return next((i for i in rec["items"] if i["id"] == aid), None)


def _clean_label(label: object, default: str) -> str:
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(label or ""))
    s = " ".join(s.split())[:LABEL_MAX].strip()
    return s or default


def _new(rec: dict, cred: dict, label: str = "") -> dict:
    taken = {str(i.get("label") or "").lower() for i in rec["items"]}
    n = next(k for k in range(1, len(taken) + 2) if f"account {k}" not in taken)   # the first free number
    it = {"id": "a_" + _secrets.token_hex(4), "label": _clean_label(label, f"Account {n}"),
          "added": time.time(), "cred": cred, "limited_until": 0}
    rec["items"].append(it)
    rec["active"] = it["id"]
    return it


def _pending(rec: dict, now: float) -> dict | None:
    p = rec.get("pending")
    return p if isinstance(p, dict) and float(p.get("until") or 0) > now else None


# ---- reading the live credential into the store ----------------------------------------------------------------------
def _sync(engine: str, mod, rec: dict, adopt: bool, now: float) -> bool:
    """Bring the store in line with the live credential; returns True when `rec` changed (the caller saves).
    - no account stored yet: the live credential becomes "Account 1", active;
    - it is the active account's (same person): the stored copy follows it (a refreshed token);
    - it is another stored account's: for an engine that can tell people apart (`account_same`), a turn of the
      previous account refreshed its tokens into the shared file - that account's copy follows, and unless `adopt`
      (an explicit sign-in) the active account is put back; otherwise that account was signed in again: it is active;
    - it is nobody's: the next sign-in after "Add an account" (marker) is a new account, any other replaces the
      active one's credential (as with a single account)."""
    live = _capture(mod)
    if live is None:
        return False
    if not rec["items"]:
        _new(rec, live)
        rec.pop("pending", None)
        return True
    active = _item(rec, rec["active"])
    hit = next((i for i in rec["items"] if _same(mod, live, i["cred"])), None)
    if hit is not None and hit is active:
        if hit["cred"] != live:
            hit["cred"] = live
            return True
        return False
    if hit is not None:
        if hit["cred"] != live:
            hit["cred"] = live
        if getattr(mod, "account_same", None) is not None and not adopt:
            try:
                mod.account_apply(active["cred"])
            except Exception:  # noqa: BLE001
                log.warning("account_apply failed")
        else:
            rec["active"] = hit["id"]
            rec.pop("pending", None)
        return True
    p = _pending(rec, now)
    if p:
        _new(rec, live, p.get("label"))
        rec.pop("pending", None)
    else:
        active["cred"] = live
    return True


def sync(engine: str, adopt: bool = False) -> dict:
    """The record of `engine` after reading the live credential (saved when it changed)."""
    mod = _need(engine)
    with _lock:
        rec = _rec(engine)
        if _sync(engine, mod, rec, adopt, time.time()):
            _save(engine, rec)
        return rec


def signed_in(engine: str) -> None:
    """A sign-in of this engine just succeeded (token pasted, device code entered): store it. After
    `begin_add` it is a new account; otherwise it replaces the active one's credential."""
    if supported(engine):
        sync(engine, adopt=True)


def ensure(engine: str) -> None:
    """Called before each launch (cheap): capture a refresh of the live credential, and put the active account back
    when a turn of another one refreshed its tokens into the shared file after a switch."""
    if supported(engine):
        try:
            sync(engine)
        except Exception:  # noqa: BLE001 - never blocks a turn
            log.warning("accounts: ensure failed")


# ---- what the API and the UI read ------------------------------------------------------------------------------------
def auto_on() -> bool:
    v = config.load_config().get("account_auto_switch", False)
    if isinstance(v, str):
        return v.strip().lower() in ("true", "on", "yes", "1")
    return v is True or (isinstance(v, (int, float)) and not isinstance(v, bool) and v != 0)


def active_id(engine: str) -> str:
    """The id of the active account ("" = none or not supported): what a kept process was started under."""
    if not supported(engine):
        return ""
    return _rec(engine)["active"]


def count(engine: str) -> int:
    """How many accounts are stored (0 = none yet, or not an engine with accounts)."""
    return len(_rec(engine)["items"]) if supported(engine) else 0


def _limited(it: dict, now: float) -> float:
    try:
        u = float(it.get("limited_until") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return u if u > now else 0.0


def public(engine: str) -> dict:
    """{accounts: [{id, label, active, limited_until, added}], auto, can_add} - never a credential."""
    _need(engine)
    rec = sync(engine)
    now = time.time()
    return {"accounts": [{"id": i["id"], "label": i["label"], "active": i["id"] == rec["active"],
                          "limited_until": _limited(i, now), "added": float(i.get("added") or 0)}
                         for i in rec["items"]],
            "auto": auto_on(), "can_add": True, "pending": bool(_pending(rec, now))}


# ---- changes -------------------------------------------------------------------------------------------------------
def begin_add(engine: str, label: str = "") -> None:
    """The next successful sign-in of `engine` (within PENDING_TTL_S) is stored as a NEW account. The credential that
    is live now is captured into the active account first, so the sign-in cannot replace it."""
    mod = _need(engine)
    with _lock:
        rec = _rec(engine)
        _sync(engine, mod, rec, False, time.time())
        rec["pending"] = {"label": _clean_label(label, ""), "until": time.time() + PENDING_TTL_S}
        if not rec["items"]:                       # not signed in yet: nothing to protect, the marker waits alone
            rec["items"] = []
            allr = dict(_all())
            allr[engine] = {"active": "", "items": [], "pending": rec["pending"]}
            config.set_secret(KEY, allr)
            return
        _save(engine, rec)


def cancel_add(engine: str) -> None:
    _need(engine)
    with _lock:
        allr = dict(_all())
        r = allr.get(engine)
        if isinstance(r, dict) and "pending" in r:
            r = {k: v for k, v in r.items() if k != "pending"}
            if r.get("items"):
                allr[engine] = r
            else:
                allr.pop(engine, None)
            config.set_secret(KEY, allr or None)


def _reapply(mod, it: dict) -> None:
    mod.account_apply(it["cred"])


def use(engine: str, aid: str) -> None:
    """Make `aid` the live account. A running turn keeps the one it started with (its environment is fixed)."""
    mod = _need(engine)
    with _lock:
        rec = _rec(engine)
        _sync(engine, mod, rec, True, time.time())     # capture a refresh of the credential we are leaving
        it = _item(rec, aid)
        if it is None:
            raise AccountError("not_found", "No such account")
        _reapply(mod, it)
        rec["active"] = aid
        _save(engine, rec)


def rename(engine: str, aid: str, label: str) -> None:
    _need(engine)
    label = _clean_label(label, "")
    if not label:
        raise AccountError("invalid", "The name cannot be empty")
    with _lock:
        rec = _rec(engine)
        it = _item(rec, aid)
        if it is None:
            raise AccountError("not_found", "No such account")
        it["label"] = label
        _save(engine, rec)


def remove(engine: str, aid: str) -> None:
    """Remove an account. The active one: another takes its place (a free one first); the last one: signed out."""
    mod = _need(engine)
    with _lock:
        rec = _rec(engine)
        _sync(engine, mod, rec, True, time.time())
        it = _item(rec, aid)
        if it is None:
            raise AccountError("not_found", "No such account")
        rec["items"] = [i for i in rec["items"] if i["id"] != aid]
        if not rec["items"]:
            clear = getattr(mod, "account_clear", None)
            if clear is not None:
                clear()
            rec.pop("pending", None)
        elif aid == rec["active"]:
            now = time.time()
            nxt = next((i for i in rec["items"] if not _limited(i, now)), rec["items"][0])
            _reapply(mod, nxt)
            rec["active"] = nxt["id"]
        _save(engine, rec)


def mark_limited(engine: str, until: float) -> None:
    """The active account has hit its usage limit until `until` (epoch)."""
    if not supported(engine):
        return
    with _lock:
        rec = _rec(engine)
        it = _item(rec, rec["active"])
        if it is not None:
            it["limited_until"] = float(until)
            _save(engine, rec)


# ---- the automatic switch ------------------------------------------------------------------------------------------
def _free(rec: dict, now: float, besides: str) -> dict | None:
    return next((i for i in rec["items"] if i["id"] != besides and not _limited(i, now)), None)


def label_of(engine: str, aid: str) -> str:
    it = _item(_rec(engine), aid)
    return it["label"] if it else ""


def pre_launch(engine: str, now: float | None = None) -> dict | None:
    """Before a turn starts: capture the live credential (`ensure`), then - when the automatic switch is on and the
    active account is marked limited with a reset in the future while another is free - switch first. Returns
    {"from", "to", "until"} (labels, reset) when it switched, else None."""
    if not supported(engine):
        return None
    ensure(engine)
    if not auto_on():
        return None
    now = time.time() if now is None else now
    try:
        with _lock:
            rec = _rec(engine)
            cur = _item(rec, rec["active"])
            if cur is None or not _limited(cur, now):
                return None
            nxt = _free(rec, now, cur["id"])
            if nxt is None:
                return None
            out = {"from": cur["label"], "to": nxt["label"], "until": _limited(cur, now)}
            use(engine, nxt["id"])
            return out
    except Exception:  # noqa: BLE001 - the turn goes on under the account that is live
        log.warning("accounts: pre-launch switch failed")
        return None


def on_limit(engine: str, text: str, error: str = "", now: float | None = None, switch: bool = True,
             account: str = "") -> dict | None:
    """A turn ended; if it ended on the engine's usage limit, remember it for the account it ran on (`account`, the
    id captured at its launch; "" = the active one) and - when the automatic switch is on and another account is
    free - switch (another turn may have switched already: the account now active is then used, if it is free). Returns None (not a limit, or not an engine with
    accounts), else {"switched": bool, "from": label, "to": label, "until": reset, "all_limited": bool,
    "earliest": epoch of the first reset among the accounts}. The caller runs the turn again when `switched`."""
    if not supported(engine):
        return None
    from maxxing import engines
    now = time.time() if now is None else now
    try:
        drv = engines.driver(engine)
        if drv.failure_kind(text or "", error or "") != "limit":
            return None
        until = drv.limit_reset(text or "", now)
    except Exception:  # noqa: BLE001
        return None
    if not until or until <= now:
        until = now + LIMIT_FALLBACK_S                 # the message gave no reset time
    with _lock:
        rec = _rec(engine)
        cur = _item(rec, account or rec["active"])
        if cur is None:
            return None
        cur["limited_until"] = float(until)
        _save(engine, rec)
        nxt = _free(rec, now, cur["id"])
        out = {"switched": False, "from": cur["label"], "to": "", "until": float(until),
               "all_limited": nxt is None and len(rec["items"]) > 1,
               "earliest": min((_limited(i, now) for i in rec["items"] if _limited(i, now)), default=float(until))}
        if cur["id"] != rec["active"]:                 # switched since this turn started
            act = _item(rec, rec["active"])
            if act is not None and not _limited(act, now) and switch and auto_on():
                out.update(switched=True, to=act["label"])
            elif nxt is not None and switch and auto_on():  # the active one is limited too: a third may be free
                use(engine, nxt["id"])
                out.update(switched=True, to=nxt["label"])
        elif nxt is not None and switch and auto_on():
            use(engine, nxt["id"])
            out.update(switched=True, to=nxt["label"])
        return out
