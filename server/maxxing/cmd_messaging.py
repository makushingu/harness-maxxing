"""`maxxing messaging status|link|test|restart|off` - the messaging apps other than Telegram (Settings -> Messaging) from
a shell. This process is not the server: what needs the running apps (test, restart, health) asks the server through
its local relay (messaging/notify.py)."""
from __future__ import annotations

import json
import time

from . import cli


def _configure(p) -> None:
    sub = p.add_subparsers(dest="mx_cmd", required=True)
    s = sub.add_parser("status", help="show the messaging apps and their state")
    s.add_argument("--json", action="store_true", help="machine-readable output")
    for name, what in (("link", "a code to send to the bot to link it (15 min)"),
                       ("test", "send a test message into the app's home conversation"),
                       ("restart", "reconnect the app"), ("off", "turn the app off (settings kept)"),
                       ("on", "turn the app on again")):
        x = sub.add_parser(name, help=what)
        x.add_argument("app", help="whatsapp, discord, slack, signal, teams, matrix, line, wechat")


def _ask(what: str, app: str) -> dict:
    from .messaging import notify
    return notify.ask(what, app)


def _handler(a) -> int:
    from .messaging import CHANNELS, store
    if a.mx_cmd == "status":
        live = _ask("health", "") or {}
        rows = []
        for cid, (name, _) in CHANNELS.items():
            st = store.settings(cid)
            rows.append({"id": cid, "name": name, "enabled": st["enabled"], "linked": bool(st["owners"]),
                         "home": st["home_name"], "mode": st["mode"], "health": (live.get("apps") or {}).get(cid)})
        if a.json:
            print(json.dumps(rows, indent=2))
            return 0
        for r in rows:
            h = r["health"]
            state = "off" if not r["enabled"] else ("running" if h else "not running") + \
                (f" - {h['error']}" if h and h.get("error") else "")
            link = f"linked to {r['home'] or '?'}" if r["linked"] else "not linked"
            print(f"{r['name']:<16} {state:<40} {link if r['enabled'] else ''}")
        if live.get("error"):
            print(f"(server not reached: {live['error']})")
        return 0
    if a.app not in CHANNELS:
        print(f"Unknown app {a.app!r}: {', '.join(CHANNELS)}")
        return 2
    if a.mx_cmd == "link":
        from .api.messaging import _configured
        from .messaging import adapter_class
        if not _configured(a.app, adapter_class(a.app)):
            print(f"{CHANNELS[a.app][0]} is not set up: Settings -> Messaging first.")
            return 1
        link = store.new_link(a.app)
        left = int(link["expires"] - time.time()) // 60
        print(f"Send this code to the {CHANNELS[a.app][0]} bot in a private conversation (valid {left} min): {link['code']}")
        return 0
    if a.mx_cmd == "on":
        from .api.messaging import _can_turn_on
        from .messaging import adapter_class
        if not _can_turn_on(a.app, adapter_class(a.app)):
            print(f"{CHANNELS[a.app][0]} is not set up: Settings -> Messaging first.")
            return 1
    if a.mx_cmd in ("off", "on"):
        store.update(a.app, enabled=a.mx_cmd == "on")
    res = _ask("test" if a.mx_cmd == "test" else "restart", a.app)
    ok = bool(res.get("ok"))
    print({"test": "Test message sent." if ok else f"Not sent: {res.get('error') or 'see the server log'}",
           "restart": "Restarted." if ok else f"Not restarted: {res.get('error') or 'see the server log'}",
           "on": "On." if ok else f"On, but not started: {res.get('error') or 'see the server log'}",
           "off": "Off."}[a.mx_cmd])
    return 0 if ok or a.mx_cmd == "off" else 1


cli.register("messaging", "messaging apps besides Telegram: WhatsApp, Discord, Slack, Signal, Teams, Matrix, LINE, "
             "WeChat (status, link, test, restart, on, off)", _configure, _handler)
