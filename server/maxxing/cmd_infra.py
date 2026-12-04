"""`maxxing infra` - where every site, database, bucket, domain and server is, and the standard recipes to create
them on this server (skill `maxxing-infra`, page Infra).

    maxxing infra status                         sources and problems of the last snapshot
    maxxing infra list [--kind K] [--json]       resources (site, worker, pages, database, bucket, domain, server, app)
    maxxing infra refresh                        gather everything now (takes 10-60 s)
    maxxing infra mail [--refresh] [--json]      e-mail: mailboxes, Cloudflare Email Routing, Hostinger, DNS health
    maxxing infra site add NAME (--dir DIR | --port PORT) [--host HOST] [--dns] [--project P] [--keep-prefix]
    maxxing infra site remove NAME | site list | reserved
    maxxing infra db install | db create NAME [--project P] | db sqlite PATH [--project P] | db backup
    maxxing infra bucket install | bucket create NAME [--public] [--project P]
    maxxing infra server connect HOST|HOSTINGER_ID [--user U] [--port N] [--label L]   (keys found or added for you)
    maxxing infra server add NAME HOST [--user U] [--port N] [--key PATH] [--label L] [--force]
    maxxing infra server rename NAME LABEL | server remove NAME | server list
    maxxing infra domain add|remove NAME | domain list   domains added by hand (any registrar: public DNS + RDAP)
    maxxing infra annotate ID [--project P] [--note TEXT] [--hide | --show]
    maxxing infra docker status | docker install [--restart]   Docker Engine (signed apt repo) + safe defaults
    maxxing infra app check FILE                 check a compose file against the rules (nothing started)
    maxxing infra app add NAME --compose FILE [--host HOST] [--dns] [--port N] [--project P]
                          [--env K=V]... [--secret K]... [--allow-socket]
    maxxing infra app list | status NAME | logs NAME [--tail N] | start|stop|restart NAME
    maxxing infra app page NAME [--off]          a page of Harness showing the app (an extension with an iframe)
    maxxing infra app remove NAME [--purge]      containers, address and page removed; data kept unless --purge

Without --host a site is https://<Harness address>/<NAME>/ (sandboxed: no access to Harness); with --host it gets
its own address (--dns creates the DNS record on Cloudflare when the token may).
"""
from __future__ import annotations

import json
import sys

from . import cli

KINDS = ("site", "worker", "pages", "database", "bucket", "domain", "server", "app")


def _configure(p) -> None:
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="sources and problems of the last snapshot")
    ls = sub.add_parser("list", help="resources of the last snapshot")
    ls.add_argument("--kind", choices=KINDS)
    ls.add_argument("--all", action="store_true", help="include hidden and system resources")
    ls.add_argument("--json", action="store_true")
    sub.add_parser("refresh", help="gather everything now")
    sub.add_parser("reserved", help="names a path site cannot take")
    ml = sub.add_parser("mail", help="e-mail (view only): mailboxes, forwards, DNS health of the mail domains")
    ml.add_argument("--refresh", action="store_true", help="skip the cache (providers 5 min, DNS 1 h)")
    ml.add_argument("--json", action="store_true")

    site = sub.add_parser("site", help="sites served by Caddy on this server").add_subparsers(dest="sub", required=True)
    a = site.add_parser("add")
    a.add_argument("name")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--dir", help="folder of a static site")
    g.add_argument("--port", type=int, help="local port of an app (127.0.0.1)")
    a.add_argument("--host", help="own address (example: shop.example.com) instead of <Harness address>/<name>/")
    a.add_argument("--dns", action="store_true", help="with --host: create the DNS record on Cloudflare")
    a.add_argument("--project")
    a.add_argument("--keep-prefix", action="store_true", help="app under /<name>/ that handles the prefix itself (basePath)")
    r = site.add_parser("remove")
    r.add_argument("name")
    site.add_parser("list")

    db = sub.add_parser("db", help="databases on this server").add_subparsers(dest="sub", required=True)
    db.add_parser("install", help="install PostgreSQL (localhost only) + nightly backups")
    c = db.add_parser("create", help="PostgreSQL database + role; URL in the vault as DB_<NAME>_URL")
    c.add_argument("name")
    c.add_argument("--project")
    s = db.add_parser("sqlite", help="declare a SQLite file (shown and backed up)")
    s.add_argument("path")
    s.add_argument("--project")
    db.add_parser("backup", help="dump every database now")

    b = sub.add_parser("bucket", help="S3 buckets (Garage) on this server").add_subparsers(dest="sub", required=True)
    b.add_parser("install", help="install Garage (single node, 127.0.0.1)")
    c = b.add_parser("create")
    c.add_argument("name")
    c.add_argument("--public", action="store_true", help="serve its files at <Harness address>/<name>/")
    c.add_argument("--project")

    sv = sub.add_parser("server", help="other servers read over SSH").add_subparsers(dest="sub", required=True)
    a = sv.add_parser("add")
    a.add_argument("name")
    a.add_argument("host")
    a.add_argument("--user", default="root")
    a.add_argument("--port", type=int, default=22)
    a.add_argument("--key", default="", help="private key file (default: the SSH defaults of root)")
    a.add_argument("--note", default="")
    a.add_argument("--label", default="", help="name shown on the page")
    a.add_argument("--force", action="store_true", help="add it even if it cannot be read now")
    c = sv.add_parser("connect", help="connect a server: a Hostinger VPS id (see `list --kind server`) or an address")
    c.add_argument("target")
    c.add_argument("--user", default="root")
    c.add_argument("--port", type=int, default=22)
    c.add_argument("--label", default="")
    rn = sv.add_parser("rename", help="change the name shown on the page")
    rn.add_argument("name")
    rn.add_argument("label")
    dm = sub.add_parser("domain", help="domains added by hand (any registrar)").add_subparsers(dest="sub", required=True)
    for verb in ("add", "remove"):
        dm.add_parser(verb).add_argument("name")
    dm.add_parser("list")
    r = sv.add_parser("remove")
    r.add_argument("name")
    sv.add_parser("list")

    rm_ = sub.add_parser("remote", help="run a topic's sessions on a server of Infra, over SSH (off by default)")
    rm_.add_argument("topic", help="projects/<p>/topics/<t>")
    rm_.add_argument("server", nargs="?", default=None, help="a server of `maxxing infra server list`")
    rm_.add_argument("dir", nargs="?", default="", help="its absolute folder on that server")
    rm_.add_argument("--credentials", action="store_true", help="send this server's Claude sign-in with each turn")
    rm_.add_argument("--off", action="store_true", help="the topic runs here again")
    rm_.add_argument("--check", action="store_true", help="test ssh, the folder and `claude` there")
    dk = sub.add_parser("docker", help="Docker Engine on this server").add_subparsers(dest="sub", required=True)
    dk.add_parser("status")
    di = dk.add_parser("install", help="install Docker (signed apt repository) and its safe defaults")
    di.add_argument("--restart", action="store_true", help="restart Docker (and its containers) to apply the defaults")
    ap = sub.add_parser("app", help="Docker apps (compose) run the standard way").add_subparsers(dest="sub", required=True)
    c = ap.add_parser("check", help="check a compose file against the rules, start nothing")
    c.add_argument("compose")
    c.add_argument("--allow-socket", action="store_true")
    c = ap.add_parser("add", help="check, install and start an app; its own HTTPS address with --host")
    c.add_argument("name")
    c.add_argument("--compose", required=True, help="the compose file (copied into the app folder)")
    c.add_argument("--host", help="its own address, e.g. n8n.example.com")
    c.add_argument("--dns", action="store_true", help="create the DNS record on Cloudflare when the token may")
    c.add_argument("--port", type=int, help="the published port Caddy serves (default: the first one)")
    c.add_argument("--project")
    c.add_argument("--env", action="append", default=[], help="KEY=VALUE written to .env (repeatable)")
    c.add_argument("--secret", action="append", default=[], help="KEY: random value, kept in the vault and .env")
    c.add_argument("--allow-socket", action="store_true", help="allow mounting the Docker socket (full control of the server)")
    ap.add_parser("list")
    for verb in ("status", "start", "stop", "restart"):
        ap.add_parser(verb).add_argument("name")
    c = ap.add_parser("logs")
    c.add_argument("name")
    c.add_argument("--tail", type=int, default=200)
    c = ap.add_parser("page", help="a page of Harness showing the app (extension app-<name>)")
    c.add_argument("name")
    c.add_argument("--off", action="store_true", help="remove the page")
    c = ap.add_parser("remove")
    c.add_argument("name")
    c.add_argument("--purge", action="store_true", help="also delete its folder (data) and its vault keys")
    an = sub.add_parser("annotate", help="project, note or hide a resource")
    an.add_argument("id")
    an.add_argument("--project")
    an.add_argument("--note")
    h = an.add_mutually_exclusive_group()
    h.add_argument("--hide", action="store_true")
    h.add_argument("--show", action="store_true")


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _status(snap: dict | None) -> int:
    from . import infra
    if not snap:
        print("No snapshot yet: `maxxing infra refresh` (or turn the Infra page on in Settings -> Features).")
        return 1
    import time
    print(f"Snapshot {int((time.time() - snap['generated_at']) / 60)} min old, took {snap.get('took_ms', 0) / 1000:.1f} s"
          + ("" if infra.enabled() else "  (Infra page off: no background refresh)"))
    src = snap.get("sources") or {}
    for n, s in (src.get("servers") or {}).items():
        print(f"  server {n:<20} {'ok' if s.get('ok') else 'ERROR ' + str(s.get('error'))}")
    for prov in ("cloudflare", "hostinger", "vercel", "netlify", "supabase", "github"):
        s = src.get(prov) or {}
        if not s.get("connected"):
            print(f"  {prov:<27} not connected (no key in Settings -> Keys)")
            continue
        bad = {k: v for k, v in (s.get("sections") or {}).items() if v not in ("ok", None)}
        print(f"  {prov:<27} key {s.get('key')}" + (f" - {s['error']}" if s.get("error") else "")
              + ("" if not bad else " - " + ", ".join(f"{k}: {v}" for k, v in bad.items())))
    res = [r for r in snap.get("resources") or [] if not r.get("hidden")]
    counts: dict[str, int] = {}
    for r in res:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    print("  " + ", ".join(f"{v} {k}{'s' if v > 1 else ''}" for k, v in sorted(counts.items())))
    probs = [r for r in res if r["status"] in ("warn", "down")]
    for r in probs:
        print(f"  {r['status'].upper():<5} {r['kind']:<9} {r['name']:<45} {r['location']:<12} {r.get('status_detail') or ''}")
    return 0


def _handler(a) -> int:
    from . import infra
    from .infra import actions, caddy, registry
    try:
        if a.action == "status":
            return _status(infra.load_snapshot())
        if a.action == "refresh":
            print("Refreshing (servers, Cloudflare, Hostinger, URL checks)...", flush=True)
            snap = infra.refresh()
            if snap is None:
                print("a refresh is already running in this process")
                return 1
            return _status(snap)
        if a.action == "list":
            snap = infra.load_snapshot() or {}
            res = [r for r in snap.get("resources") or [] if (not a.kind or r["kind"] == a.kind)
                   and (a.all or (not r.get("hidden") and not r["details"].get("system")))]
            if a.json:
                _print(res)
                return 0
            for r in res:
                url = r["urls"][0] if r["urls"] else ""
                print(f"{r['status']:<7} {r['kind']:<9} {r['name'][:50]:<50} {r['location']:<12} {url}")
            if not snap:
                print("No snapshot yet: `maxxing infra refresh`.")
            return 0
        if a.action == "remote":
            from . import remote_run
            topic = a.topic.strip("/")
            if a.off:
                remote_run.save(topic, "")
                print(f"{topic} runs on this server again")
                return 0
            if a.server:
                b = remote_run.save(topic, a.server, a.dir, a.credentials)
                print(f"{topic} runs on {b['server']} in {b['dir']}"
                      + (" (this server's Claude sign-in sent)" if b["credentials"] else " (its own Claude sign-in)"))
            cur = remote_run.setting(topic)
            if not cur:
                print(f"{topic} runs on this server")
                return 0
            if not a.server:
                print(json.dumps(cur))
            if a.check or a.server:
                r = remote_run.check(remote_run.target(topic))
                print(("ok: Claude Code " + r.get("version", "")) if r["ok"] else f"not ready: {r['error']}")
                return 0 if r["ok"] else 1
            return 0
        if a.action == "reserved":
            print(" ".join(caddy.reserved()))
            return 0
        if a.action == "mail":
            from .infra import mailinfo
            v = mailinfo.view(a.refresh)
            if a.json:
                _print(v)
            else:
                _mail_summary(v)
            return 0
        if a.action == "site":
            if a.sub == "list":
                for s in caddy.list_sites():
                    print(f"{s['name']:<30} {s['mode']:<5} {s.get('project', ''):<20} {s['file']}")
                return 0
            if a.sub == "remove":
                _print(caddy.remove_site(a.name))
                infra.mark_stale()
                return 0
            res = caddy.add_site(a.name, root=a.dir, port=a.port, host=a.host, project=a.project, keep_prefix=a.keep_prefix)
            if a.host and a.dns:
                ip = _public_ipv4()
                from .infra import providers
                res["dns"] = providers.cf_point(a.host, ip) if ip else {"done": False, "message": "no public IPv4 found"}
            infra.mark_stale()
            _print(res)
            return 0
        if a.action == "db":
            if a.sub == "install":
                print("Installing PostgreSQL (1-2 min)...", flush=True)
                _print(actions.pg_install())
            elif a.sub == "create":
                _print(actions.pg_create(a.name, a.project))
            elif a.sub == "sqlite":
                _print(actions.declare_sqlite(a.path, a.project))
            else:
                results = actions.backup_all()
                for x in results:
                    print(f"{'ok   ' if x['ok'] else 'FAIL '} {x['name']:<30} {x['file'] or x['error']}")
                if not results:
                    print("nothing to back up (no PostgreSQL database, no declared SQLite file)")
                infra.mark_stale()
                return 0 if all(x["ok"] for x in results) else 1
            infra.mark_stale()
            return 0
        if a.action == "bucket":
            if a.sub == "install":
                print("Installing Garage...", flush=True)
                _print(actions.garage_install())
            else:
                _print(actions.bucket_create(a.name, a.public, a.project))
            infra.mark_stale()
            return 0
        if a.action == "server":
            if a.sub == "list":
                for s in registry.servers():
                    print(f"{s['name']:<20} {s.get('user')}@{s['host']}:{s.get('port', 22)}  {s.get('key') or ''}  {s.get('note') or ''}")
                return 0
            if a.sub == "remove":
                if not registry.remove_server(a.name):
                    print(f"{a.name}: no such server", file=sys.stderr)
                    return 1
                print(f"{a.name} removed")
                infra.mark_stale()
                return 0
            if a.sub == "rename":
                _print(registry.rename_server(a.name, a.label))
                infra.mark_stale()
                return 0
            if a.sub == "connect":
                from .infra import connect
                try:
                    if a.target.isdigit():
                        _print(connect.connect_hostinger(f"server:hostinger:{a.target}", a.label))
                    else:
                        _print(connect.connect_host(a.target, a.user, a.port, a.label))
                except connect.ConnectError as e:
                    print(f"error: {e}", file=sys.stderr)
                    if e.extra.get("command"):
                        print(f"Run this on {a.target} (as {a.user}), then connect again:\n  {e.extra['command']}", file=sys.stderr)
                    return 2
                infra.mark_stale()
                return 0
            _print(actions.server_add(a.name, a.host, a.user, a.port, a.key, a.note, a.force, a.label))
            infra.mark_stale()
            return 0
        if a.action == "domain":
            if a.sub == "list":
                for n in registry.load()["domains"]:
                    print(n)
                return 0
            if a.sub == "add":
                print(f"{registry.add_domain(a.name)} added (shown after the next refresh)")
            elif not registry.remove_domain(a.name):
                print(f"{a.name}: not added by hand", file=sys.stderr)
                return 1
            else:
                print(f"{a.name} removed")
            infra.mark_stale()
            return 0
        if a.action in ("docker", "app"):
            return _docker(a, infra)
        if a.action == "annotate":
            hidden = True if a.hide else (False if a.show else None)
            _print(registry.annotate(a.id, a.project, a.note, hidden))
            infra.mark_stale()
            return 0
    except (caddy.CaddyError, actions.ActionError, registry.RegistryError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)       # (ValueError: remote_run.RemoteError, a bad topic path)
        return 2
    return 2


def _docker(a, infra) -> int:
    from .infra import docker
    if a.action == "docker":
        if a.sub == "status":
            _print(docker.info())
            return 0
        print("Installing Docker / writing its defaults...", flush=True)
        res = docker.install(a.restart)
        _print(res)
        if res.get("restart_needed"):
            print("The defaults apply at the next Docker restart: maxxing infra docker install --restart "
                  "(restarts every container)")
        infra.mark_stale()
        return 0
    if a.sub == "check":
        doc, notes = docker.validate(open(a.compose).read(), "check", a.allow_socket)
        for n in notes:
            print("note:", n)
        print("ok: the file follows the rules")
        return 0
    if a.sub == "list":
        for x in docker.app_list():
            print(f"{x['name']:<24} {x.get('url') or 'local only':<40} {x.get('project') or '':<20} {x['dir']}")
        return 0
    if a.sub == "add":
        env = {}
        for kv in a.env:
            k, sep, v = kv.partition("=")
            if not sep:
                raise ValueError(f"--env {kv}: KEY=VALUE")
            env[k] = v
        print(f"Starting {a.name} (pulling the images can take a few minutes)...", flush=True)
        res = docker.app_add(a.name, open(a.compose).read(), a.host, a.port, a.project, env, a.secret, a.allow_socket)
        if a.host and a.dns and res.get("url"):
            ip = _public_ipv4()
            from .infra import providers
            res["dns"] = providers.cf_point(a.host, ip) if ip else {"done": False, "message": "no public IPv4 found"}
        infra.mark_stale()
        _print(res)
        return 0
    if a.sub == "status":
        _print(docker.app_status(a.name))
        return 0
    if a.sub == "logs":
        sys.stdout.write(docker.app_logs(a.name, a.tail))
        return 0
    if a.sub in ("start", "stop", "restart"):
        _print(docker.app_action(a.name, a.sub))
    elif a.sub == "page":
        _print(docker.page_remove(a.name) if a.off else docker.page_create(a.name))
    elif a.sub == "remove":
        _print(docker.app_remove(a.name, a.purge))
    infra.mark_stale()
    return 0


def _mail_summary(v: dict) -> None:
    import time
    print(f"E-mail (providers read {int((time.time() - (v.get('generated_at') or time.time())) / 60)} min ago"
          + ("" if v.get("mail_page") else "; E-mail page off") + ")")
    print(f"Mailboxes of the E-mail page: {len(v['mailboxes'])}")
    for b in v["mailboxes"]:
        lc = b.get("last_check") or {}
        state = "not checked yet" if not lc else ("ok" if lc.get("ok") else "ERROR " + (lc.get("error") or ""))
        print(f"  {b['address']:<40} {b.get('imap_host') or ''}  {state}")
    cf, hs = v["cloudflare"], v["hostinger"]
    if not cf.get("connected"):
        print("Cloudflare: not connected (no key in Settings -> Keys)")
    elif cf.get("error"):
        print(f"Cloudflare: {cf['error']} {cf.get('message') or ''}")
    else:
        on = [z for z in cf["zones"] if (z.get("routing") or {}).get("enabled")]
        print(f"Cloudflare Email Routing: {len(on)} zone(s) on, {len(cf['zones'])} visible")
        if cf.get("missing_permission_zones"):
            print(f"  {cf['missing_permission_zones']} zone(s) unreadable: {cf['fix']}")
        if cf.get("addresses_fix"):
            print(f"  destination addresses unreadable: {cf['addresses_fix']}")
    if not hs.get("connected"):
        print("Hostinger: not connected")
    elif hs.get("error"):
        print(f"Hostinger: {hs['error']} {hs.get('message') or ''}")
    else:
        print(f"Hostinger Email: {len(hs['orders'])} plan(s)" if hs["orders"] else "Hostinger: no Hostinger e-mail plan")
    for r in v["routes"]:
        to = ", ".join(t["address"] + (" (in the E-mail page)" if t.get("account") else "")
                       + (" (not verified)" if t.get("verified") is False else "") for t in r["to"])
        extra = f" -> {to}" if to else (f" -> worker {r['worker']}" if r.get("worker") else "")
        print(f"  {r['address']:<40} {r['via']:<10} {r['kind']}{extra}{'' if r['enabled'] else '  (off)'}")
    print("DNS health:")
    for d in v["domains"]:
        bad = [p for p in d["problems"] if p["level"] in ("error", "warn")]
        print(f"  {d['domain']:<40} {'ok' if not bad else f'{len(bad)} problem(s)'}")
        for p in d["problems"]:
            if p["level"] == "info" and p["code"] == "no_mail":
                continue
            print(f"    {p['level'].upper():<5} {p['text']}" + (f"\n          fix: {p['fix']}" if p["fix"] else ""))


def _public_ipv4() -> str | None:
    import ipaddress
    from .infra import probe
    for i in probe.server().get("ips") or []:
        try:
            a = ipaddress.ip_address(i["ip"])
        except ValueError:
            continue
        if a.version == 4 and a.is_global:
            return i["ip"]
    return None


cli.register("infra", "sites, databases, buckets, domains and servers: list them, create them the standard way",
             _configure, _handler)
