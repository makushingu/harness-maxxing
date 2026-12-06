"""Notifications into the messaging apps (besides Telegram): the feed's alerts with their buttons, sign-in and server
alerts, cron reports, agent results. Called next to the Telegram bridge's own calls (feed.py, telegram/gateway.py).

Never raises, never blocks the caller. In the server process the core sends them on its loop; in another process
(a cron run, a CLI command) they are relayed to the server (POST /api/messaging/relay on 127.0.0.1, with a key only
root can read), since some apps keep their connection in the server (Signal, WhatsApp by QR code).
"""
from __future__ import annotations

import contextlib
import hmac
import logging
import os
import secrets
import threading
from typing import Any

from .. import config
from . import CHANNELS, store

log = logging.getLogger("maxxing.messaging")
KINDS = ("alerts", "crons", "system", "agents")


def any_on() -> bool:
    try:
        return any(store.settings(c)["enabled"] for c in CHANNELS)
    except Exception:  # noqa: BLE001
        return False


def relay_key() -> str:
    p = config.state_dir("messaging") / "relay.key"
    for _ in range(3):
        try:
            k = p.read_text().strip()
            if len(k) >= 32:
                if p.stat().st_mode & 0o077:
                    os.chmod(p, 0o600)
                return k
        except OSError:
            pass
        k = secrets.token_urlsafe(32)
        tmp = p.with_name(f".relay.key.{os.getpid()}.{secrets.token_hex(4)}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(k)
        try:
            os.link(tmp, p)                            # atomic, and never over a key another process just made
            return k
        except FileExistsError:
            continue                                   # another process won: read its key
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    raise OSError("cannot create the messaging relay key")


def relay_ok(key: str) -> bool:
    return bool(key) and hmac.compare_digest(key.encode(), relay_key().encode())


def _relay(payload: dict) -> None:
    import httpx
    try:
        httpx.post(f"http://127.0.0.1:{config.local_port()}/api/messaging/relay", json=payload,
                   headers={"X-Maxxing-Relay": relay_key(), "X-Maxxing": "1"}, timeout=15)
    except Exception as e:  # noqa: BLE001 - the server is down: nothing to do
        log.info("messaging relay failed: %s", e)


def ask(what: str, app: str, timeout: float = 60) -> dict:
    """From another process (the CLI): ask the server about its apps (health) or to act (test, restart)."""
    import httpx
    try:
        r = httpx.post(f"http://127.0.0.1:{config.local_port()}/api/messaging/relay",
                       json={"what": what, "app": app}, headers={"X-Maxxing-Relay": relay_key(), "X-Maxxing": "1"},
                       timeout=timeout)
        return r.json() if r.status_code == 200 else {"error": f"HTTP {r.status_code}"}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


async def answer(payload: dict) -> dict:
    """In the server: the questions of `ask` (they wait for their answer)."""
    from .core import core, running
    c = running()
    what, app = payload.get("what"), str(payload.get("app") or "")
    if what == "health":
        return {"apps": {cid: ch.health() for cid, ch in (c.channels.items() if c else [])}}
    if app not in CHANNELS:
        return {"ok": False, "error": "unknown app"}
    if what == "restart":
        if not store.settings(app)["enabled"]:
            await core().stop_channel(app)
            return {"ok": True}
        return {"ok": await core().start_channel(app) is not None}
    if what == "test":
        from .texts import w
        st = store.settings(app)
        if not st["home"]:
            return {"ok": False, "error": "not linked"}
        sent = await core().say(core().channel(app), st["home"], w("test", config.load_config().get("language") or "en"))
        return {"ok": bool(sent)}
    return {"ok": False, "error": "unknown question"}


def handle(payload: dict) -> None:
    """In the server: run one notification (from this process or relayed)."""
    from .core import running
    c = running()
    if c is None:
        return
    what = payload.get("what")
    if what == "alert":
        c.submit(c.alert(payload.get("ev") or {}))
    elif what == "alert_update":
        c.submit(c.alert_update(None, payload.get("ev") or {}))
    elif what == "report" and payload.get("kind") in KINDS:
        c.submit(c.report(payload["kind"], str(payload.get("md") or ""), bool(payload.get("silent"))))


def _out(payload: dict) -> None:
    try:
        if not any_on():
            return
        from .core import running
        if running() is not None:
            handle(payload)
        else:
            # not a daemon: a cron run or a CLI command that ends at once still hands its notification over
            threading.Thread(target=_relay, args=(payload,), daemon=False).start()
    except Exception:  # noqa: BLE001
        log.exception("messaging notification failed")


def feed_alert(ev: dict, new: bool) -> None:
    """feed.py: an alert (an event with a ref and buttons) is new or changed."""
    if isinstance(ev, dict) and ev.get("id") is not None:
        _out({"what": "alert" if new else "alert_update", "ev": _plain(ev)})


def report(kind: str, md: str, silent: bool = False) -> None:
    """A message into the home conversation of the apps that take `kind`."""
    if kind in KINDS and (md or "").strip():
        _out({"what": "report", "kind": kind, "md": md[:6000], "silent": silent})


def _plain(ev: dict) -> dict:
    out: dict[str, Any] = {}
    for k, v in ev.items():
        if isinstance(v, (str, int, float, bool, type(None), list, dict)):
            out[k] = v
    return out
