"""`maxxing hub` - several accounts on this server (the Accounts page), from a terminal; and `maxxing managed`,
what an account answers to its Hub.

    maxxing hub enable|disable                 switch the feature on / off (as Settings -> Features)
    maxxing hub check                          is this server ready (Incus, its network and storage, domain, Caddy)
    maxxing hub setup [--pool-gb N] [--dir]    install Incus and give it a network and a storage pool
    maxxing hub org [--name N] [--domain D] [--brand N] [--cpu N] [--memory-gb N] [--disk-gb N] [--share on|off]
    maxxing hub rule FEATURE all|account|free [on|off]     who decides a feature (see `maxxing hub status`)
    maxxing hub keys NAME...                   the keys of this server's vault every account gets (none = no key)
    maxxing hub claude api-key|token|none      the Claude connection given to accounts (value on stdin)
    maxxing hub status [--json]                the accounts, their state and what they use
    maxxing hub create ID [--name N] [--cpu N] [--memory-gb N] [--disk-gb N] [--claude own|org]   (password on stdin)
    maxxing hub set ID [--name N] [--cpu N] [--memory-gb N] [--disk-gb N] [--claude own|org] [--feature KEY=on|off]
    maxxing hub password ID                    a new password for an account (on stdin)
    maxxing hub suspend|resume|retry ID        stop / start an account; run a failed creation again
    maxxing hub enter ID                       a one-minute link that opens the account (its owner is told)
    maxxing hub log ID                         what its creation or last update printed
    maxxing hub delete ID --yes                the account and everything in it, for good
    maxxing hub sync                           tell every account the organization's rules again
    maxxing hub update                         every account gets this server's version (snapshot before, put back on failure)

    maxxing managed status                     is this Harness an account of a Hub, and what the Hub decides
    maxxing managed apply                      (run by the Hub) the organization's rules, as JSON on stdin
    maxxing managed release --yes              leave the organization's rules (the data stays)
"""
from __future__ import annotations

import json
import sys

from . import cli


def _limits_args(p) -> None:
    p.add_argument("--cpu", type=int)
    p.add_argument("--memory-gb", type=int)
    p.add_argument("--disk-gb", type=int)


def _limits(a) -> dict | None:
    lim = {k: getattr(a, k) for k in ("cpu", "memory_gb", "disk_gb") if getattr(a, k, None) is not None}
    return lim or None


def _configure(p) -> None:
    sub = p.add_subparsers(dest="cmd")
    for name in ("enable", "disable", "check", "sync", "update"):
        sub.add_parser(name)
    s = sub.add_parser("setup", help="install Incus, its network and its storage pool")
    s.add_argument("--pool-gb", type=int, default=0)
    s.add_argument("--dir", action="store_true", help="a plain folder instead of a btrfs pool (no disk limit)")
    s = sub.add_parser("org", help="the organization: name, domain of the accounts, product name, default limits")
    s.add_argument("--name")
    s.add_argument("--domain")
    s.add_argument("--brand")
    s.add_argument("--share", choices=["on", "off"], help="a folder every account and this Harness read and write")
    _limits_args(s)
    s = sub.add_parser("rule", help="who decides a feature: all (everyone the same), account (you, one by one), free")
    s.add_argument("feature")
    s.add_argument("mode", choices=["all", "account", "free"])
    s.add_argument("value", nargs="?", choices=["on", "off"], default="on")
    s = sub.add_parser("keys", help="the vault keys every account gets")
    s.add_argument("names", nargs="*")
    s = sub.add_parser("claude", help="the Claude connection given to accounts (value on stdin)")
    s.add_argument("kind", choices=["api-key", "token", "none"])
    s = sub.add_parser("status", help="the accounts and what they use")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("create", help="a new account (password on stdin)")
    s.add_argument("id")
    s.add_argument("--name", default="")
    s.add_argument("--claude", choices=["own", "org"], default="own")
    _limits_args(s)
    s = sub.add_parser("set", help="change an account")
    s.add_argument("id")
    s.add_argument("--name")
    s.add_argument("--claude", choices=["own", "org"])
    s.add_argument("--feature", action="append", default=[], metavar="KEY=on|off")
    _limits_args(s)
    for name in ("password", "suspend", "resume", "retry", "provision", "enter", "log"):
        sub.add_parser(name).add_argument("id")
    s = sub.add_parser("delete", help="an account and everything in it, for good")
    s.add_argument("id")
    s.add_argument("--yes", action="store_true")


def _gb(n: int) -> str:
    return f"{n / 2**30:.1f} GB"


def _stdin_secret(what: str) -> str:
    if sys.stdin.isatty():
        import getpass
        return getpass.getpass(f"{what}: ")
    return sys.stdin.read().strip("\r\n")


def _handler(a) -> int:
    from . import config, hub
    cmd = a.cmd or "status"
    try:
        return _run(a, cmd, config, hub)
    except (hub.HubError, hub.IncusError) as e:
        print(str(e), file=sys.stderr)
        return 1


def _run(a, cmd, config, hub) -> int:   # noqa: C901 - one branch per sub-command
    if cmd in ("enable", "disable"):
        from . import managed
        if cmd == "enable" and managed.active():
            print("This Harness is itself an account of a Hub: it cannot host accounts", file=sys.stderr)
            return 1
        config.update_config(accounts_feature=cmd == "enable")
        print("Accounts: " + ("on (the Accounts page; next: maxxing hub check)" if cmd == "enable" else "off"))
        return 0
    if not hub.enabled():
        print("Accounts are off: `maxxing hub enable` (or Settings -> Features)", file=sys.stderr)
        return 1
    if cmd == "check":
        c = hub.check()
        hints = {"no_incus": "Incus is not installed: maxxing hub setup",
                 "no_pool": "Incus has no storage pool: maxxing hub setup",
                 "no_network": "Incus has no network: maxxing hub setup",
                 "no_disk_quota": "the storage pool is a plain folder: no disk limit per account (note)",
                 "no_domain": "no domain for the accounts: maxxing hub org --domain example.com "
                              "(DNS: *.example.com -> this server)",
                 "no_caddy": "Caddy is not serving this server (accounts need HTTPS addresses): install with ACCESS=domain",
                 "managed": "this Harness is itself an account of a Hub"}
        print(f"Incus: {c['version'] or 'missing'}   pool: {(c['pool'] or {}).get('driver') or '-'}   "
              f"network: {'yes' if c['network'] else 'no'}   domain: {c['domain'] or '-'}")
        for p in c["problems"]:
            print("  ! " + hints.get(p, p))
        print("Ready" if c["ready"] else "Not ready")
        return 0 if c["ready"] else 1
    if cmd == "setup":
        for line in hub.setup(a.pool_gb, "dir" if a.dir else "btrfs"):
            print(line)
        return 0
    if cmd == "org":
        ch = {}
        if a.name is not None:
            ch["name"] = a.name
        if a.domain is not None:
            ch["domain"] = a.domain
        if a.brand is not None:
            ch["brand_name"] = a.brand
        if _limits(a):
            ch["limits"] = _limits(a)
        if a.share is not None:
            ch["share"] = a.share == "on"
        o = hub.set_org(ch) if ch else hub.org()
        failed = {k: v for k, v in hub.sync_all().items() if v} if ch else {}
        lim = o["limits"]
        print(f"Organization: {o['name'] or '-'}   domain: {o['domain'] or '-'}   product name: {o['brand']['name'] or '-'}")
        print(f"Default limits: {lim['cpu']} CPU, {lim['memory_gb']} GB memory, {lim['disk_gb']} GB disk")
        print(f"Keys given to accounts: {', '.join(o['keys']) or '-'}   Claude: {o['claude'] or '-'}")
        print("Shared folder: " + (f"on ({hub.share_dir()})" if o["share"] else "off"))
        for k, v in failed.items():
            print(f"  ! {k}: {v}", file=sys.stderr)
        return 1 if failed else 0
    if cmd == "rule":
        hub.set_org({"features": {a.feature: {"mode": a.mode, "value": a.value == "on"}}})
        failed = {k: v for k, v in hub.sync_all().items() if v}
        print(f"{a.feature}: {a.mode}" + ("" if a.mode == "free" else f" ({a.value})"))
        for k, v in failed.items():
            print(f"  ! {k}: {v}", file=sys.stderr)
        return 1 if failed else 0
    if cmd == "keys":
        hub.set_org({"keys": a.names})
        failed = {k: v for k, v in hub.sync_all().items() if v}
        print("Keys given to accounts: " + (", ".join(a.names) or "none"))
        for k, v in failed.items():
            print(f"  ! {k}: {v}", file=sys.stderr)
        return 1 if failed else 0
    if cmd == "claude":
        if a.kind == "none":
            hub.set_org_claude(None)
        else:
            if a.kind == "token":
                print("Note: a Claude subscription is personal. Giving yours to other people is your own "
                      "responsibility; an API key is made for an organization.", file=sys.stderr)
            hub.set_org_claude("api_key" if a.kind == "api-key" else "token", _stdin_secret("Value"))
        failed = {k: v for k, v in hub.sync_all().items() if v}
        print("Claude connection of the organization: " + a.kind)
        for k, v in failed.items():
            print(f"  ! {k}: {v}", file=sys.stderr)
        return 1 if failed else 0
    if cmd == "status":
        st = hub.status()
        if getattr(a, "json", False):                  # `maxxing hub` alone has no --json
            print(json.dumps(st, indent=2))
            return 0
        h = st["host"]
        print(f"This server: {h['cpus']} CPU, {_gb(h['memory'])} memory, {_gb(h['disk_free'])} disk free")
        print(f"Accounts ({len(st['accounts'])}):")
        for r in st["accounts"]:
            live = r["live"] or {}
            use = (f"{_gb(live['memory'])} memory, {_gb(live['disk'])} disk" if live.get("state") == "running" else "")
            extra = f"  {r['step']}: {r['error']}" if r["status"] == "error" else (f"  ({r['step']})" if r["status"] == "creating" else "")
            lim = r["limits"]
            print(f"  {r['id']:<16} {r['status']:<9} {r['url']:<40} {lim['cpu']} CPU / {lim['memory_gb']} GB / {lim['disk_gb']} GB   {use}{extra}")
        rules = [f"{k}={v['mode']}" + ("" if v["mode"] == "free" else f":{'on' if v['value'] else 'off'}")
                 for k, v in st["org"]["features"].items() if v["mode"] != "free"]
        print("Rules: " + (", ".join(rules) or "every account decides its own features"))
        return 0
    if cmd == "create":
        acc = hub.create(a.id, a.name, _stdin_secret("Password of the account"), _limits(a), None, a.claude)
        print(f"Creating {acc['id']} (several minutes: the container, then Harness inside)...")
        acc = hub.provision(acc["id"])
        print(f"Ready: {hub.url_of(acc['id'])}")
        return 0
    if cmd in ("provision", "retry"):
        acc = hub.provision(a.id)
        print(f"Ready: {hub.url_of(acc['id'])}")
        return 0
    if cmd == "set":
        ch = {}
        if a.name is not None:
            ch["name"] = a.name
        if a.claude:
            ch["claude"] = a.claude
        if _limits(a):
            ch["limits"] = _limits(a)
        feats = {}
        for f in a.feature:
            k, _, v = f.partition("=")
            if v not in ("on", "off"):
                print(f"--feature {f}: write KEY=on or KEY=off", file=sys.stderr)
                return 2
            feats[k] = v == "on"
        if feats:
            ch["features"] = feats
        hub.update(a.id, ch)
        print(f"{a.id}: changed")
        return 0
    if cmd == "password":
        hub.set_password(a.id, _stdin_secret("New password"))
        print(f"{a.id}: new password set (every browser signed in to it is signed out)")
        return 0
    if cmd in ("suspend", "resume"):
        acc = getattr(hub, cmd)(a.id)
        print(f"{a.id}: {acc['status']}")
        return 0
    if cmd == "enter":
        print(hub.enter_url(a.id))
        return 0
    if cmd == "log":
        print(hub.log_tail(a.id, 200))
        return 0
    if cmd == "delete":
        if not a.yes:
            print(f"This deletes the account {a.id} and everything in it, for good. Add --yes to do it.", file=sys.stderr)
            return 2
        hub.delete(a.id)
        print(f"{a.id}: deleted")
        return 0
    if cmd == "sync":
        res = hub.sync_all()
        for k, v in res.items():
            print(f"  {k}: {v or 'ok'}")
        return 1 if any(res.values()) else 0
    if cmd == "update":
        res = hub.update_all()
        for r in res:
            print(f"  {r['account']}: {'ok' if r['ok'] else ('skipped' if r.get('skipped') else 'FAILED')} {r['message']}")
        return 1 if any(not r["ok"] and not r.get("skipped") for r in res) else 0
    return 2


def _managed_configure(p) -> None:
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("status")
    sub.add_parser("apply")
    sub.add_parser("release").add_argument("--yes", action="store_true")


def _managed_handler(a) -> int:
    from . import managed
    cmd = a.cmd or "status"
    if cmd == "apply":
        try:
            doc = json.loads(sys.stdin.read())
            res = managed.apply(doc)
        except (ValueError, managed.ManagedError) as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        print(json.dumps(res))
        return 0
    if cmd == "release":
        if not a.yes:
            print("This Harness leaves its organization's rules (keys and connection of the organization are "
                  "removed, your data stays). Add --yes to do it.", file=sys.stderr)
            return 2
        print("Released" if managed.release() else "This Harness is not an account of a Hub")
        return 0
    pub = managed.public()
    if not pub:
        print("This Harness is its own (not an account of a Hub)")
        return 0
    print(f"Account {pub['account']} of {pub['org'] or 'an organization'}")
    for k, v in pub["locked"].items():
        print(f"  {k}: {'on' if v else 'off'} (decided by the organization)")
    if pub["keys"]:
        print("  organization keys: " + ", ".join(pub["keys"]))
    if pub["claude"]:
        print("  Claude connection of the organization")
    return 0


cli.register("hub", "several accounts on this server, each with a Harness of its own (the Accounts page)",
             _configure, _handler)
cli.register("managed", "this Harness as an account of a Hub: what its organization decides",
             _managed_configure, _managed_handler)
