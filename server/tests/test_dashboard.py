import json
import sys
import time
import types

import pytest

from _org_helpers import client, org  # noqa: F401
from maxxing import config, crons, health, widgets


@pytest.fixture
def fakes(monkeypatch):
    """Fake sessions service + Telegram gateway (owned by other modules)."""
    config.update_config(tasks_page=True)                  # the Tasks widget comes with the Tasks page (off when new)
    now = time.time()
    svc = types.ModuleType("maxxing.sessions.service")
    svc.list_sessions = lambda path=None, archived=None: [
        {"id": "a" * 36, "title": "Blog post", "path": "projects/acme/topics/blog", "state": "running",
         "unread": False, "updated": now, "archived": False},
        {"id": "b" * 36, "title": "Old", "path": "", "state": "idle", "unread": True, "updated": now - 3 * 86400,
         "archived": False},
        {"id": "c" * 36, "title": "Archived", "path": "", "state": "idle", "unread": True, "updated": now,
         "archived": True}]
    monkeypatch.setitem(sys.modules, "maxxing.sessions.service", svc)
    import maxxing.sessions as pkg
    monkeypatch.setattr(pkg, "service", svc, raising=False)
    gw = types.ModuleType("maxxing.telegram.gateway")
    gw.status = lambda: {"configured": True, "running": True, "bot": {"username": "acme_bot"}, "last_error": None}
    monkeypatch.setitem(sys.modules, "maxxing.telegram.gateway", gw)
    import maxxing.telegram as tpkg
    monkeypatch.setattr(tpkg, "gateway", gw, raising=False)
    monkeypatch.setattr(health, "_systemctl_show_all", lambda names: {})


def _show_all():
    """Every built-in visible (the default layout hides some)."""
    from maxxing import widgets
    config.update_config(dashboard={"order": [b.id for b in widgets.BUILTINS], "hidden": []}, tasks_page=True)


def _by_id(client, q=""):
    return {w["id"]: w for w in client.get("/api/dashboard" + q).json()["widgets"]}


def test_builtins(client, org, fakes):
    client.post("/api/tasks", json={"title": "Late", "due": "2000-01-01"})
    j = crons.create_job({"name": "Nightly", "command": "false"})
    crons.run_job(j["id"])
    ws = _by_id(client)
    # default layout: no usage, "Make it yours" last; duplicates and modules not set up hidden
    assert list(ws) == ["activity", "server", "day", "tasks", "crons", "backup", "telegram", "customize"]
    assert {w for w, v in ws.items() if v["hidden"]} == {"crons", "backup", "telegram"}
    assert ws["crons"]["card"] is None and ws["customize"]["card"]["blocks"][1]["grid"] is True
    client.put("/api/dashboard/layout", json={"order": list(ws), "hidden": []})
    ws = _by_id(client)
    for w in ws.values():
        assert w["error"] is None, (w["id"], w["error"])
        assert w["source"] == "builtin" and w["hidden"] is False and w["card"]["blocks"]
        assert "updated" in w["card"]
    act = ws["activity"]["card"]
    stats = {s["label"]: s["value"] for s in act["blocks"][0]["items"]}
    assert {k: v for k, v in stats.items() if k != "Tokens today"} == {"Running": 1, "Unread": 1, "Today": 1}
    assert all(s.get("icon") for s in act["blocks"][0]["items"])             # drawn as tiles
    items = act["blocks"][1]["items"]
    assert [i["title"] for i in items] == ["Blog post", "Old"]
    assert items[0]["href"] == "/sessions/" + "a" * 36
    assert items[0]["crumbs"] and items[0]["avatar"]["text"] == items[0]["crumbs"][0]
    assert "tone" not in act["blocks"][0]["items"][2]                       # None values stripped
    t = ws["tasks"]["card"]
    assert [b["type"] for b in t["blocks"]] == ["rings", "stats", "list"]
    ring = t["blocks"][0]["items"][0]
    assert ring["value"] == 0 and len(ring["spark"]) == 7
    late = t["blocks"][2]["items"][0]
    assert t["status"] == "warn" and late["title"] == "Late" and late["badge"]["tone"] == "error"
    c = ws["crons"]["card"]
    assert c["status"] == "error" and c["blocks"][1]["items"][0]["title"] == "Nightly"
    assert c["blocks"][2]["type"] == "chart" and len(c["blocks"][2]["series"][0]["points"]) == 14
    assert [b["type"] for b in ws["server"]["card"]["blocks"]][:3] == ["progress"] * 3      # no usage seen: server only
    cpu, mem, disk = ws["server"]["card"]["blocks"][:3]
    assert cpu["format"] == disk["format"] == "percent" and mem["unit"] == "GB" and "format" not in mem
    assert ws["backup"]["card"]["blocks"][0]["items"][0]["title"] == "Not configured"
    assert ws["telegram"]["card"]["blocks"][0]["items"][1]["value"] == "@acme_bot"


def test_missing_modules_are_isolated(client, org, monkeypatch):
    _show_all()
    monkeypatch.setitem(sys.modules, "maxxing.sessions.service", None)        # import -> ImportError
    monkeypatch.setitem(sys.modules, "maxxing.telegram.gateway", None)
    import maxxing.sessions as spkg
    import maxxing.telegram as tpkg
    monkeypatch.delattr(spkg, "service", raising=False)            # `from .x import y` uses the attribute
    monkeypatch.delattr(tpkg, "gateway", raising=False)
    monkeypatch.setattr(health, "_systemctl_show_all", lambda names: {})
    ws = _by_id(client)
    assert ws["activity"]["card"] is None and "not available" in ws["activity"]["error"]
    assert ws["telegram"]["error"] is None and ws["telegram"]["card"]["blocks"][0]["items"][0]["title"] == "Not configured"
    assert ws["tasks"]["error"] is None


def test_slow_widget_does_not_hold_the_page(client, org, fakes, monkeypatch):
    from maxxing.api import dashboard
    from maxxing import widgets
    monkeypatch.setattr(dashboard, "SOFT_S", 0.2)
    real = widgets.card
    calls = []

    def card(wid, force=False):
        if wid == "server":
            calls.append(wid)
            time.sleep(0.6)
        return real(wid, force)
    monkeypatch.setattr(widgets, "card", card)
    t0 = time.time()
    ws = _by_id(client)
    assert time.time() - t0 < 0.55
    assert ws["server"]["pending"] is True and ws["server"]["card"] is None and ws["server"]["error"] is None
    assert "pending" not in ws["tasks"] and ws["tasks"]["card"]
    one = client.get("/api/dashboard/widgets/server").json()           # joins the running computation
    assert one["card"]["blocks"] and "pending" not in one and calls == ["server"]


def test_slow_extension_card_past_its_ttl_stays_on_screen_while_recomputed(client, org, fakes, monkeypatch):
    """A card() slower than SOFT_S whose cache expired: the dashboard answers with the last card (stale, pending),
    not an empty placeholder; the follow-up fetch gets the new one."""
    from maxxing.api import dashboard
    monkeypatch.setattr(dashboard, "SOFT_S", 0.2)
    d = org.ws / "extensions" / "slowcard"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"name": "Slow", "type": "widget", "ttl": 1}))
    (d / "api.py").write_text("import time\nN = [0]\ndef card(ctx):\n    N[0] += 1\n    if N[0] > 1:\n"
                              "        time.sleep(0.6)\n    return {'blocks': [{'type': 'stat', 'label': 'n', "
                              "'value': N[0]}]}\n")
    first = _by_id(client)["slowcard"]
    assert first["card"]["blocks"][0]["value"] == 1 and "stale" not in first
    time.sleep(1.1)                                                      # past the ttl
    w = _by_id(client)["slowcard"]
    assert w["pending"] is True and w["stale"] is True and w["card"]["blocks"][0]["value"] == 1
    one = client.get("/api/dashboard/widgets/slowcard").json()
    assert one["card"]["blocks"][0]["value"] == 2 and "stale" not in one and "pending" not in one


def test_french_labels(client, org, fakes):
    config.update_config(language="fr")
    ws = _by_id(client)
    assert ws["tasks"]["title"] == "Tâches" and ws["tasks"]["card"]["title"] == "Tâches"


def test_backup_and_usage(client, org, fakes, monkeypatch):
    _show_all()
    config.update_config(backup={"repo": "acme/memory"}, usage_widget=True)
    (config.state_dir("backup") / "history.jsonl").write_text(
        json.dumps({"at": time.time() - 3600, "ok": True, "files": 12, "commit": "abc"}) + "\n")
    monkeypatch.setattr(health, "_fetch_usage", lambda: {"available": True, "five_hour": {"pct": 85.0, "resets_at": "x"},
                                                          "seven_day": {"pct": 10.0, "resets_at": None}})
    ws = _by_id(client)
    b = ws["backup"]["card"]
    assert b["status"] == "ok" and b["blocks"][0]["items"][0]["value"] == "1 h ago"
    assert b["blocks"][0]["items"][1]["value"] == 12
    assert "usage" not in ws                                                  # merged into Server and usage
    u = ws["server"]["card"]
    assert u["title"] == "Server and usage" and u["blocks"][0]["type"] == "rings"
    five, week = u["blocks"][0]["items"]
    assert u["status"] in ("warn", "error") and five["value"] == 85.0 and five["tone"] == "warn" and "hint" not in week
    assert [b["type"] for b in u["blocks"][1:4]] == ["progress"] * 3


def test_codex_plan_windows_on_the_server_card(client, org, fakes, monkeypatch):
    """Codex on a ChatGPT plan: the windows its rollout prints (token_count.rate_limits) become the usage rings."""
    from maxxing import providers
    from maxxing.engines import codex
    monkeypatch.setattr(health, "engine_usage", lambda: {"id": "codex", "label": "Codex", "model": "gpt-5",
                                                         "provider": "chatgpt", "provider_label": "ChatGPT", "quota": None})
    monkeypatch.setattr(providers, "get", lambda pid: {"id": pid, "quota": "chatgpt"})
    assert widgets.server()["title"] == "Server"                                # nothing seen yet: the server alone
    now = time.time()
    codex.record_rate_limits({"primary": {"used_percent": 42.0, "window_minutes": 300, "resets_at": now + 3600},
                              "secondary": {"used_percent": 97, "window_minutes": 10080, "resets_at": now - 1},
                              "plan_type": "plus"})
    codex.record_rate_limits({"primary": {"used_percent": "x"}})               # junk: the last good reading stays
    card = widgets.server()
    ring = card["blocks"][0]
    assert ring["title"] == "Codex · Plus" and [r["value"] for r in ring["items"]] == [42.0, 0.0]   # past reset: 0
    assert [r["label"] for r in ring["items"]] == ["5-hour window", "7-day window"]
    codex.account_clear()                                                       # signed out: not the old account's
    assert codex.limits() is None and widgets.server()["title"] == "Server"
    codex.record_rate_limits({"primary": {"used_percent": 5, "window_minutes": 300}})
    codex.account_apply({"tokens": {"refresh_token": "r"}})                     # another account
    assert codex.limits() is None


def test_codex_limits_damaged_file_keeps_the_server_card(client, org, fakes, monkeypatch):
    """A damaged limits.json (plan not a text, minutes not a number) neither breaks the card nor hides CPU/disk."""
    import json
    from maxxing import providers
    from maxxing.engines import codex
    monkeypatch.setattr(health, "engine_usage", lambda: {"id": "codex", "label": "Codex", "model": "gpt-5",
                                                         "provider": "chatgpt", "provider_label": "ChatGPT", "quota": None})
    monkeypatch.setattr(providers, "get", lambda pid: {"id": pid, "quota": "chatgpt"})
    f = codex.limits_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"at": 1, "windows": [{"pct": 50, "minutes": "abc"}, {"pct": 10, "minutes": True}],
                             "plan": 5}))
    lim = codex.limits()
    assert lim["plan"] == "" and [w["minutes"] for w in lim["windows"]] == [None, None]
    ring = widgets.server()["blocks"][0]
    assert ring["title"] == "Codex" and [r["value"] for r in ring["items"]] == [50.0, 10.0]
    monkeypatch.setattr(widgets, "_usage_blocks", lambda force: 1 / 0)          # any other failure: the server alone
    card = widgets.server()
    assert card["title"] == "Server" and [b["label"] for b in card["blocks"][:3]] == ["CPU", "Memory", "Disk"]



def test_codex_limits_nan_or_huge_pct_is_skipped(client, org):
    """limits.json with pct NaN, Infinity or an integer past the float range: that window is dropped, the JSON stays
    strict and the other windows still show."""
    import json
    from maxxing.engines import codex
    f = codex.limits_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('{"at": 1, "windows": [{"pct": NaN}, {"pct": Infinity}, {"pct": 1' + "0" * 400 + '},'
                 ' {"pct": 20, "resets_at": NaN}, {"pct": 30, "resets_at": 1' + "0" * 400 + '}]}')
    lim = codex.limits(now=100.0)
    assert [w["pct"] for w in lim["windows"]] == [20.0, 30.0]
    assert [w["resets_at"] for w in lim["windows"]] == [None, None]
    json.dumps(lim, allow_nan=False)


def _openrouter_says(monkeypatch, body: str) -> list:
    """GET /api/v1/key of OpenRouter answered with `body` (raw JSON text); the list counts the calls."""
    import io
    import urllib.request
    from maxxing import providers
    calls = []

    def urlopen(req, timeout=None):
        calls.append(req.full_url)
        return io.BytesIO(body.encode())
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(providers, "_cache", {})
    return calls


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_openrouter_usage_with_nan_or_infinity_stays_strict_json(monkeypatch, value):
    """json.loads reads NaN / Infinity (and 1e400 as inf): never handed to the strict encoder of /api/usage (a 500)."""
    from maxxing import providers
    _openrouter_says(monkeypatch, '{"data": {"usage": %s, "limit": %s, "limit_remaining": %s}}' % (value, value, value))
    u = providers.openrouter_usage("k")
    assert u == {"used": 0.0, "limit": None, "remaining": None, "free_tier": False}
    json.dumps(u, allow_nan=False)


@pytest.mark.parametrize("value", ['"x"', '"10"', '{"a": 1}', "[1]", "true", "1" + "0" * 400])
def test_openrouter_usage_keeps_only_numbers(monkeypatch, value):
    """limit / limit_remaining / usage not a number: None (0 spent), never handed to the client that formats them."""
    from maxxing import providers
    _openrouter_says(monkeypatch, '{"data": {"usage": %s, "limit": %s, "limit_remaining": %s}}' % (value, value, value))
    assert providers.openrouter_usage("k") == {"used": 0.0, "limit": None, "remaining": None, "free_tier": False}
    _openrouter_says(monkeypatch, '{"data": {"usage": 1.5, "limit": 10, "limit_remaining": 8.5}}')
    assert providers.openrouter_usage("k") == {"used": 1.5, "limit": 10.0, "remaining": 8.5, "free_tier": False}


def test_simultaneous_openrouter_usage_reads_make_one_request(monkeypatch):
    """Several tabs refreshing on an empty cache: one GET, the others wait for its reading."""
    import threading
    import urllib.request
    from maxxing import providers
    calls = _openrouter_says(monkeypatch, '{"data": {"usage": 2, "limit": 10, "limit_remaining": 8}}')
    slow = urllib.request.urlopen

    def urlopen(req, timeout=None):
        time.sleep(0.3)
        return slow(req, timeout)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    out, start = [], threading.Barrier(20)

    def read():
        start.wait()
        out.append(providers.openrouter_usage("k"))
    threads = [threading.Thread(target=read) for _ in range(20)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    assert len(calls) == 1 and len(out) == 20 and all(u and u["remaining"] == 8.0 for u in out)


def test_codex_limits_seen_at_nan_stays_strict_json(client, org):
    from maxxing.engines import codex
    f = codex.limits_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('{"at": NaN, "windows": [{"pct": 20}]}')
    lim = codex.limits(now=100.0)
    assert lim["seen_at"] is None and [w["pct"] for w in lim["windows"]] == [20.0]
    json.dumps(lim, allow_nan=False)

def test_layout_and_extensions(client, org, fakes):
    d = org.ws / "extensions" / "counter"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"name": "Counter", "type": "widget", "icon": "hash", "ttl": 300}))
    (d / "api.py").write_text("N = [0]\ndef card(ctx):\n    N[0] += 1\n    return {'blocks': [{'type': 'stat', "
                              "'label': 'n', 'value': N[0]}]}\n")
    e = org.ws / "extensions" / "crashy"
    e.mkdir()
    (e / "manifest.json").write_text(json.dumps({"type": "widget"}))
    (e / "api.py").write_text("def card(ctx):\n    raise RuntimeError('db down')\n")

    assert client.put("/api/dashboard/layout", json={"order": ["counter", "server", "counter"],
                                                     "hidden": ["backup"]}).json() == {"ok": True}
    assert config.load_config()["dashboard"] == {"order": ["counter", "server"], "hidden": ["backup"]}
    widgets = client.get("/api/dashboard").json()["widgets"]
    ids = [w["id"] for w in widgets]
    assert ids[:2] == ["counter", "server"] and "crashy" in ids
    wmap = {w["id"]: w for w in widgets}
    assert wmap["backup"]["hidden"] is True and wmap["backup"]["card"] is None
    assert wmap["counter"]["source"] == "extension" and wmap["counter"]["title"] == "Counter"
    assert wmap["counter"]["card"]["blocks"][0]["value"] == 1
    assert wmap["crashy"]["card"] is None and "db down" in wmap["crashy"]["error"]

    assert client.get("/api/dashboard/widgets/counter").json()["card"]["blocks"][0]["value"] == 1   # cached
    assert client.get("/api/dashboard/widgets/counter?force=1").json()["card"]["blocks"][0]["value"] == 2
    assert client.get("/api/dashboard/widgets/backup").json()["card"] is not None    # explicit fetch of hidden
    assert client.get("/api/dashboard/widgets/nope").status_code == 404

    client.patch("/api/extensions/counter", json={"enabled": False})
    assert "counter" not in _by_id(client)


def test_day_timeline(client, org, fakes, monkeypatch):
    import datetime as dt
    from maxxing import widgets
    hourly = crons.create_job({"name": "Hourly", "command": "true", "schedule": "0 * * * *"})
    crons.create_job({"name": "Every minute", "command": "true", "schedule": "* * * * *"})
    crons.create_job({"name": "Off", "command": "true", "schedule": "0 3 * * *", "enabled": False})
    crons.run_job(hourly["id"])
    # read the day at 00:05 of today: after ~21:36 fewer than MAX_PLANNED minutes are left and the
    # "Every minute" lane is no longer dense, so the test failed every evening
    zone = widgets._zone()
    today = dt.datetime.now(zone).date()
    early = dt.datetime(today.year, today.month, today.day, 0, 5, tzinfo=zone).timestamp()
    monkeypatch.setattr(widgets, "time", types.SimpleNamespace(time=lambda: early))
    card = widgets.day()
    stats = {s["label"]: s["value"] for s in card["blocks"][0]["items"]}
    assert stats["Runs today"] == 1 and stats["Failed today"] == 0
    tl = card["blocks"][1]
    assert tl["type"] == "timeline" and tl["end"] - tl["start"] == 86400 and tl["start"] <= tl["now"] < tl["end"]
    lanes = {l["name"]: l for l in tl["lanes"]}
    assert "Off" not in lanes                                         # disabled, never ran today
    h = lanes["Hourly"]
    assert h["dense"] is False and h["color"] and h["href"] == f"/settings/crons?job={hourly['id']}"
    states = [e["state"] for e in h["events"]]
    assert states[0] == "ok" and set(states[1:]) <= {"planned"}
    assert all(tl["start"] <= e["at"] < tl["end"] for e in h["events"])
    assert lanes["Every minute"]["dense"] is True                     # too many runs: drawn as a band
    assert len(lanes["Every minute"]["events"]) <= widgets.MAX_PLANNED


def test_day_timeline_on_a_dst_day(client, org, fakes, monkeypatch):
    """25 October 2026 lasts 25 h in Paris: the axis ends at the next local midnight, not 86400 s later."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    from maxxing import widgets
    config.update_config(timezone="Europe/Paris")
    paris = ZoneInfo("Europe/Paris")
    noon = dt.datetime(2026, 10, 25, 12, 0, tzinfo=paris).timestamp()
    monkeypatch.setattr(widgets, "time", types.SimpleNamespace(time=lambda: noon))
    crons.create_job({"name": "Late", "command": "true", "schedule": "30 23 * * *"})
    tl = widgets.day()["blocks"][1]
    assert tl["start"] == dt.datetime(2026, 10, 25, tzinfo=paris).timestamp()
    assert tl["end"] == dt.datetime(2026, 10, 26, tzinfo=paris).timestamp() and tl["end"] - tl["start"] == 25 * 3600
    late = {l["name"]: l for l in tl["lanes"]}["Late"]
    assert [e["label"] for e in late["events"]] == ["23:30"]          # was cut off at 23:00


def test_day_timeline_empty(client, org, fakes):
    from maxxing import widgets
    card = widgets.day()
    assert card["blocks"][0]["type"] == "markdown"                    # nothing today: no zero counters
    nxt = card["blocks"][1]["items"][0]                               # the next run, or how to get one
    assert nxt.get("href")


def test_crons_cards_cached_until_their_files_change(client, org, fakes, monkeypatch):
    _show_all()
    from maxxing import widgets
    j = crons.create_job({"name": "Nightly", "command": "true"})
    calls = []
    real = widgets.crons
    monkeypatch.setattr(widgets, "BUILTINS", [widgets.Builtin(b.id, b.title, b.icon, b.span,
                        (lambda f, real=real: calls.append(1) or real(f)) if b.id == "crons" else b.fn,
                        b.available, b.sig) for b in widgets.BUILTINS])
    assert _by_id(client)["crons"]["card"]["blocks"][1]["items"] == [] and len(calls) == 1
    _by_id(client)
    assert len(calls) == 1                                         # nothing changed: cached
    crons.run_job(j["id"])                                         # runs.jsonl appended (any process)
    assert _by_id(client)["crons"]["card"]["blocks"][1]["items"][0]["title"] == "Nightly" and len(calls) == 2
    config.update_config(language="fr")                            # labels follow the language at once
    assert _by_id(client)["crons"]["card"]["title"] == "Tâches planifiées" and len(calls) == 3
    _by_id(client, "?force=1")
    assert len(calls) == 4                                         # force recomputes
    monkeypatch.setattr(widgets, "CARD_CACHE_S", 0)
    _by_id(client)
    assert len(calls) == 5                                         # at most CARD_CACHE_S old


def test_default_layout_and_customize(client, org, fakes, monkeypatch):
    from maxxing import extensions
    # a saved layout is kept as it is; a widget it does not know comes after, "Make it yours" stays last
    client.put("/api/dashboard/layout", json={"order": ["server", "activity"], "hidden": ["activity"]})
    d = config.workspace() / "extensions" / "sales"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"id": "sales", "name": {"en": "Sales", "fr": "Ventes"}, "type": "widget"}))
    (d / "api.py").write_text("def card(ctx):\n    return {'title': 'Sales', 'blocks': []}\n")
    extensions.scan()
    ws = client.get("/api/dashboard").json()["widgets"]
    ids = [w["id"] for w in ws]
    assert ids[:2] == ["server", "activity"] and ids[-2:] == ["sales", "customize"]
    assert {w["id"] for w in ws if w["hidden"]} == {"activity"}
    config.update_config(language="fr")
    assert next(w for w in client.get("/api/dashboard").json()["widgets"] if w["id"] == "sales")["title"] == "Ventes"
    assert next(e for e in client.get("/api/extensions").json() if e["id"] == "sales")["name"] == "Ventes"
    # the old "Claude usage" card shown, "Server" hidden: "Server and usage" stays on screen; ids it no longer knows
    # ("usage", the removed Shopify card) are dropped
    client.put("/api/dashboard/layout", json={"order": ["usage", "server", "shopify"], "hidden": ["server"]})
    ws = {w["id"]: w for w in client.get("/api/dashboard").json()["widgets"]}
    assert "usage" not in ws and "shopify" not in ws and ws["server"]["hidden"] is False
    client.put("/api/dashboard/layout", json={"order": ["usage", "server"], "hidden": ["usage", "server"]})
    assert next(w for w in client.get("/api/dashboard").json()["widgets"] if w["id"] == "server")["hidden"] is True
    # the examples open a new session in the Harness topic with the request typed in
    card = client.get("/api/dashboard/widgets/customize").json()["card"]
    hrefs = [i["href"] for i in card["blocks"][1]["items"]]
    assert len(hrefs) == 6 and all(h.startswith("/sessions?path=projects/system/topics/harness&new=1&prompt=") for h in hrefs)
    # icons of the app, not emoji (the built-in cards look like the rest of the UI)
    assert all(i["icon"] and "emoji" not in i for i in card["blocks"][1]["items"])


def test_reduced_motion_drops_the_entrance_delays():
    # the dashboard charts fade in with `backwards` fill and delays up to ~0.7 s: with "reduce motion" the
    # delays must go too, or the dots and bars stay invisible for that long
    from pathlib import Path
    css = (Path(__file__).resolve().parents[2] / "web/src/styles/globals.css").read_text()
    # the global block (other, one-line blocks of the same media query come before it)
    block = css.split("@media (prefers-reduced-motion: reduce) {\n  *, *::before, *::after {", 1)[1].split("\n}\n", 1)[0]
    assert "animation-delay: 0ms !important" in block


def test_dashboard_scans_the_extensions_folder_once_per_request(client, org, fakes, monkeypatch):
    from maxxing import extensions
    for i in range(6):
        d = org.ws / "extensions" / f"w{i}"
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"type": "widget"}))
        (d / "api.py").write_text("def card(ctx):\n    return {'blocks': []}\n")
    _by_id(client)                                     # first scan
    calls = []
    real = extensions._signature
    monkeypatch.setattr(extensions, "_signature", lambda: calls.append(1) or real())
    widgets = _by_id(client)
    assert all(widgets[f"w{i}"]["card"] is not None for i in range(6))
    assert all("_ext" not in w for w in widgets.values())
    assert len(calls) == 1                             # was 1 + one per extension widget
    assert _by_id(client) and len(calls) == 2
    assert client.get("/api/dashboard/widgets/w0").json()["card"] is not None and len(calls) == 3


def test_a_stuck_card_holds_one_thread_however_often_it_is_reloaded(client, org, fakes, monkeypatch, tmp_path):
    from maxxing import extensions
    from maxxing.api import dashboard
    monkeypatch.setattr(dashboard, "TIMEOUT_S", 0.2)
    flag = tmp_path / "release"
    d = org.ws / "extensions" / "slow"
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({"type": "widget"}))
    (d / "api.py").write_text("import os, time\n\ndef card(ctx):\n    end = time.time() + 10\n"
                              f"    while not os.path.exists({str(flag)!r}) and time.time() < end:\n"
                              "        time.sleep(0.02)\n    return {'blocks': []}\n")
    try:
        errors = [client.get("/api/dashboard/widgets/slow").json()["error"]
                  for _ in range(extensions.EXT_WORKERS + 1)]
        assert errors[0].startswith("timed out") and all("previous call" in e for e in errors[1:])
        assert extensions._stuck == 1                  # was one more taken thread per reload, then "busy"
    finally:
        flag.write_text("")
    for _ in range(100):
        if extensions._stuck == 0:
            break
        time.sleep(0.05)
    assert extensions._stuck == 0 and not extensions._stuck_keys
    assert client.get("/api/dashboard/widgets/slow").json()["card"] is not None


def test_a_card_with_nan_fails_alone(client, org, fakes):
    for eid, value in (("nan", "float('nan')"), ("fine", "1")):
        d = org.ws / "extensions" / eid
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"type": "widget"}))
        (d / "api.py").write_text("def card(ctx):\n    return {'blocks': [{'type': 'stat', 'label': 'x', "
                                  f"'value': {value}}}]}}\n")
    r = client.get("/api/dashboard")
    assert r.status_code == 200
    widgets = _by_id(client)
    assert widgets["nan"]["error"] and widgets["fine"]["card"] is not None


def test_a_card_with_a_lone_surrogate_fails_alone(client, org, fakes):
    """A file name read with os.listdir ('caf\\udce9.txt') in one card made the whole /api/dashboard a 500."""
    for eid, value in (("surr", "'caf\\udce9.txt'"), ("fine", "1")):
        d = org.ws / "extensions" / eid
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({"type": "widget"}))
        (d / "api.py").write_text("def card(ctx):\n    return {'blocks': [{'type': 'stat', 'label': 'x', "
                                  f"'value': {value}}}]}}\n")
    r = client.get("/api/dashboard")
    assert r.status_code == 200
    widgets = _by_id(client)
    assert widgets["surr"]["error"] and widgets["fine"]["card"] is not None


def test_the_tasks_widget_follows_the_tasks_page(client, org, fakes):
    config.update_config(tasks_page=False)
    assert "tasks" not in _by_id(client)
    config.update_config(tasks_page=True)
    assert "tasks" in _by_id(client)


def test_hand_edited_dashboard_order_falls_back_to_default(client, org, fakes):
    from maxxing import widgets
    default = [w["id"] for w in client.get("/api/dashboard").json()["widgets"]]
    for bad in ({"order": 5, "hidden": []}, {"order": ["server"], "hidden": 7}, ["server"]):
        config.save_config({**config.load_config(), "dashboard": bad})       # as edited by hand, not merged
        r = client.get("/api/dashboard")
        assert r.status_code == 200
        ws = r.json()["widgets"]
        if bad == {"order": ["server"], "hidden": 7}:
            assert ws[0]["id"] == "server" and not any(w["hidden"] for w in ws)
        else:
            assert [w["id"] for w in ws] == default
            assert {w["id"] for w in ws if w["hidden"]} == widgets.default_hidden() & set(default)


def test_a_lone_surrogate_widget_id_is_dropped_from_the_layout(client, org, fakes):
    """Valid JSON that config.json cannot store: the id is dropped like any bad id, no 500."""
    r = client.put("/api/dashboard/layout", content=b'{"order": ["\\ud800", "x"], "hidden": ["\\udfff"]}',
                   headers={"content-type": "application/json"})
    assert r.status_code == 200, r.text
    assert client.get("/api/dashboard").status_code == 200
    assert config.load_config()["dashboard"] == {"order": ["x"], "hidden": []}


def test_usage_times_in_the_workspace_time_zone(client, org, monkeypatch):
    # the server clock is often UTC: reset and retry times are shown on the workspace clock (Settings timezone)
    import datetime as dt
    from zoneinfo import ZoneInfo
    from maxxing import widgets
    config.update_config(timezone="Asia/Kathmandu")                  # UTC+5:45: no server runs on it
    at = time.time() + 600
    local = dt.datetime.fromtimestamp(at, ZoneInfo("Asia/Kathmandu"))
    assert widgets._clock(at) == local.strftime("%H:%M")
    today = dt.datetime.now(ZoneInfo("Asia/Kathmandu")).date()
    assert widgets._reset(at) == local.strftime("%H:%M" if local.date() == today else "%d/%m %H:%M")
    later = at + 3 * 86400
    assert widgets._reset(later) == dt.datetime.fromtimestamp(later, ZoneInfo("Asia/Kathmandu")).strftime("%d/%m %H:%M")


def test_two_layout_saves_at_once_both_keep_their_change(client, org, monkeypatch):
    from maxxing.api import dashboard as dash
    real = config._lock

    class Late:                                    # another save gets in just before this one takes the lock
        done = False

        def __enter__(self):
            if not Late.done:
                Late.done = True
                monkeypatch.setattr(config, "_lock", real)
                dash._save(desk=[{"id": "server", "x": 1, "y": 2, "w": 300, "h": 200}])
            return real.__enter__()

        def __exit__(self, *a):
            return real.__exit__(*a)

    monkeypatch.setattr(config, "_lock", Late())
    dash._save(spans={"server": 3})
    saved = config.load_config()["dashboard"]
    assert saved["spans"] == {"server": 3} and [it["id"] for it in saved["desk"]] == ["server"]


def test_layout_keeps_widths_and_desktop_widgets(client, org):
    ids = [w["id"] for w in client.get("/api/dashboard").json()["widgets"]]
    assert client.put("/api/dashboard/layout", json={"order": ids, "hidden": ["server"],
                                                     "spans": {"server": 3, "activity": 9, "x" * 80: 2}}).json() == {"ok": True}
    assert config.load_config()["dashboard"]["spans"] == {"server": 3}
    # a client that does not know widths (order + hidden only) keeps them
    client.put("/api/dashboard/layout", json={"order": ids, "hidden": ["server"]})
    assert config.load_config()["dashboard"]["spans"] == {"server": 3}
    body = client.get("/api/dashboard").json()
    server = next(w for w in body["widgets"] if w["id"] == "server")
    assert server["span"] == 3 and server["hidden"] is True and server["card"] is None
    assert client.get("/api/dashboard/desk").json() == {"items": []}

    # on the desktop: placed once, boxes clamped; a hidden widget keeps its card there
    items = [{"id": "server", "x": 40, "y": -5, "w": 10, "h": 300}, {"id": "server", "x": 1, "y": 1, "w": 300, "h": 300},
             {"id": "ghost", "x": 0, "y": 0, "w": 300, "h": 200}, {"id": "activity", "x": "a"}]
    assert client.put("/api/dashboard/desk", json={"items": items}).json() == {"ok": True}
    assert client.get("/api/dashboard/desk").json()["items"] == [
        {"id": "server", "x": 40, "y": 0, "w": 200, "h": 300}, {"id": "ghost", "x": 0, "y": 0, "w": 300, "h": 200}]
    body = client.get("/api/dashboard").json()
    server = next(w for w in body["widgets"] if w["id"] == "server")
    assert server["hidden"] is True and server["card"]["blocks"] and "_desk" not in server
    # the layout of the home page does not touch it
    client.put("/api/dashboard/layout", json={"order": ids, "hidden": [], "spans": {}})
    saved = config.load_config()["dashboard"]
    assert "spans" not in saved and [it["id"] for it in saved["desk"]] == ["server", "ghost"]
    client.put("/api/dashboard/desk", json={"items": []})
    assert "desk" not in config.load_config()["dashboard"]
