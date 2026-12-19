from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import time

import pytest
from pathlib import Path

from maxxing import feed, feedhooks


def test_post_list_group_dedupe_read(client, mx):
    r = client.post("/api/feed", json={"title": "Hello", "body": "World", "level": "success", "source": "mail"})
    assert r.status_code == 200 and r.json()["event"]["title"] == "Hello"
    assert client.post("/api/feed", json={"title": "x", "level": "nope"}).status_code == 400
    assert client.post("/api/feed", json={"title": " "}).status_code == 400
    # dedupe per source
    a = client.post("/api/feed", json={"title": "Order 1", "source": "shop", "dedupe": "o1"}).json()
    b = client.post("/api/feed", json={"title": "Order 1", "source": "shop", "dedupe": "o1"}).json()
    assert a["duplicate"] is False and b["duplicate"] is True
    # group: repeats fold into one unread row
    for _ in range(3):
        client.post("/api/feed", json={"title": "Jobs OK", "source": "crons", "group": "ok", "level": "success"})
    lst = client.get("/api/feed").json()
    grouped = [e for e in lst["events"] if e["title"] == "Jobs OK"]
    assert len(grouped) == 1 and grouped[0]["count"] == 3
    assert lst["unread"] == 3 and {s["source"] for s in lst["sources"]} == {"mail", "shop", "crons"}
    assert [e["source"] for e in client.get("/api/feed", params={"source": "shop"}).json()["events"]] == ["shop"]
    # read: one source, then everything
    assert client.post("/api/feed/read", json={"source": "shop"}).json()["unread"] == 2
    client.post("/api/feed", json={"title": "Jobs OK", "source": "crons", "group": "ok", "level": "success"})
    assert client.post("/api/feed/read", json={"all": True}).json()["unread"] == 0
    # a read row is not grown any more: a new one starts
    client.post("/api/feed", json={"title": "Jobs OK", "source": "crons", "group": "ok", "level": "success"})
    assert len([e for e in client.get("/api/feed").json()["events"] if e["title"] == "Jobs OK"]) == 2
    eid = lst["events"][0]["id"]
    assert client.delete(f"/api/feed/{eid}").json() == {"ok": True}
    # paging
    page = client.get("/api/feed", params={"limit": 1}).json()
    assert len(page["events"]) == 1 and page["more"] is True
    assert client.get("/api/feed", params={"limit": 1, "before": page["events"][0]["id"]}).json()["events"]


def test_unread_errors_count_for_the_home_badge(client, mx):
    feed.post("Boom", level="error", source="shop")
    feed.post("Fyi", level="info", source="shop")
    d = client.get("/api/feed").json()
    assert d["unread"] == 2 and d["unread_errors"] == 1 and d["sources"][0]["unread_errors"] == 1
    feed.mark_read(everything=True)
    assert client.get("/api/feed").json()["unread_errors"] == 0


def test_rules_and_telegram_routing(client, mx, monkeypatch):
    sent = []
    from maxxing.telegram import gateway
    monkeypatch.setattr(gateway, "feed_notify", lambda ev, loud=False: sent.append((ev["title"], loud)))
    feed.post("Boom", level="error", source="shop")            # auto: error -> loud
    feed.post("Careful", level="warning", source="shop")       # auto: warning -> silent
    feed.post("Fyi", level="info", source="shop")              # auto: info -> off
    feed.post("Cron failed", level="error", source="crons")    # own thread (Crons) -> off by default
    assert sent == [("Boom", True), ("Careful", False)]
    s = client.put("/api/feed/settings", json={"rules": {"shop": "loud", "crons": "silent"}}).json()
    assert {x["source"]: x["rule"] for x in s["sources"]}["shop"] == "loud"
    sent.clear()
    feed.post("Fyi", level="info", source="shop")
    feed.post("Cron failed", level="error", source="crons")
    assert sent == [("Fyi", True), ("Cron failed", False)]
    assert client.put("/api/feed/settings", json={"rules": {"shop": "maybe"}}).status_code == 400
    client.put("/api/feed/settings", json={"telegram": False})
    sent.clear()
    feed.post("Boom", level="error", source="shop")
    assert sent == []
    msg, markup = gateway.feed_message({"id": 7, "title": "Sale: 49.00 EUR", "body": "a@b.c", "level": "success",
                                        "source": "stripe", "url": "https://dashboard.stripe.com/payments", "count": 1})
    assert "<b>Sale: 49.00 EUR</b>" in msg and markup["inline_keyboard"][0][0]["callback_data"] == "f:7"
    assert markup["inline_keyboard"][0][1]["url"].startswith("https://dashboard.stripe.com")


def test_webhooks_signatures_and_parsing(client, mx):
    hooks = {}
    for kind, secret in (("stripe", "whsec_test"), ("shopify", "shpss"), ("github", "ghs"), ("generic", "")):
        r = client.post("/api/feed/hooks", json={"name": f"my-{kind}", "kind": kind, "secret": secret,
                                                 "unsigned": kind == "generic"})
        assert r.status_code == 200, r.text
        hooks[kind] = r.json()
        assert "/api/hooks/" in hooks[kind]["url"] and hooks[kind]["has_secret"] == bool(secret)
    assert client.post("/api/feed/hooks", json={"name": "my-stripe", "kind": "stripe"}).status_code == 409
    assert client.post("/api/feed/hooks", json={"name": "crons", "kind": "generic", "unsigned": True}).status_code == 409
    for name in ("mail", "infra", "agents"):             # sources the product posts to by itself
        assert client.post("/api/feed/hooks", json={"name": name, "kind": "generic", "unsigned": True}).status_code == 409
    assert client.post("/api/feed/hooks", json={"name": "x", "kind": "paypal"}).status_code == 400
    path = {k: "/api/hooks/" + h["url"].rsplit("/", 1)[-1] for k, h in hooks.items()}

    # Stripe: sale, signed; bad signature refused; replay ignored
    body = json.dumps({"id": "evt_1", "type": "checkout.session.completed", "data": {"object": {
        "amount_total": 4900, "currency": "eur", "customer_details": {"email": "a@b.c"}}}}).encode()
    t = str(int(time.time()))
    sig = hmac.new(b"whsec_test", f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    ok = client.post(path["stripe"], content=body, headers={"Stripe-Signature": f"t={t},v1={sig}"})
    assert ok.status_code == 200 and ok.json()["duplicate"] is False
    assert client.post(path["stripe"], content=body, headers={"Stripe-Signature": f"t={t},v1={sig}"}).json()["duplicate"]
    assert client.post(path["stripe"], content=body, headers={"Stripe-Signature": f"t={t},v1=deadbeef"}).status_code == 401
    old = str(int(time.time()) - 3600)
    osig = hmac.new(b"whsec_test", f"{old}.".encode() + body, hashlib.sha256).hexdigest()
    assert client.post(path["stripe"], content=body, headers={"Stripe-Signature": f"t={old},v1={osig}"}).status_code == 401
    # Shopify order
    body = json.dumps({"id": 42, "name": "#1001", "total_price": "59.90", "currency": "EUR", "email": "c@d.e"}).encode()
    hm = base64.b64encode(hmac.new(b"shpss", body, hashlib.sha256).digest()).decode()
    r = client.post(path["shopify"], content=body, headers={"X-Shopify-Hmac-Sha256": hm, "X-Shopify-Topic": "orders/create",
                                                          "X-Shopify-Shop-Domain": "acme.myshopify.com", "X-Shopify-Webhook-Id": "w1"})
    assert r.status_code == 200, r.text
    assert client.post(path["shopify"], content=body, headers={"X-Shopify-Hmac-Sha256": "bad", "X-Shopify-Topic": "orders/create"}).status_code == 401
    # GitHub failed workflow
    body = json.dumps({"action": "completed", "repository": {"full_name": "acme/site"},
                       "workflow_run": {"name": "CI", "conclusion": "failure", "head_branch": "main",
                                        "html_url": "https://github.com/acme/site/actions/runs/1"}}).encode()
    gs = "sha256=" + hmac.new(b"ghs", body, hashlib.sha256).hexdigest()
    assert client.post(path["github"], content=body, headers={"X-Hub-Signature-256": gs, "X-GitHub-Event": "workflow_run",
                                                            "X-GitHub-Delivery": "d1"}).status_code == 200
    # Generic, no secret
    assert client.post(path["generic"], json={"title": "Stock low", "message": "3 left", "level": "warning",
                                              "id": "s1"}).status_code == 200
    assert client.post("/api/hooks/not-a-token", json={"title": "x"}).status_code == 404

    events = {e["source"]: e for e in client.get("/api/feed").json()["events"]}
    assert events["my-stripe"]["title"] == "Sale: 49.00 EUR" and events["my-stripe"]["level"] == "success"
    assert events["my-shopify"]["title"] == "New order #1001: 59.90 EUR"
    assert events["my-shopify"]["url"] == "https://acme.myshopify.com/admin/orders/42"
    assert events["my-github"]["level"] == "error" and "CI failure - acme/site" in events["my-github"]["title"]
    assert events["my-generic"]["title"] == "Stock low" and events["my-generic"]["body"] == "3 left"

    # test button, regenerate token (old URL dead), delete
    hid = hooks["generic"]["id"]
    assert client.post(f"/api/feed/hooks/{hid}/test").json()["event"]["source"] == "my-generic"
    new = client.patch(f"/api/feed/hooks/{hid}", json={"regenerate": True}).json()
    assert new["url"] != hooks["generic"]["url"]
    assert client.post(path["generic"], json={"title": "x"}).status_code == 404
    assert client.delete(f"/api/feed/hooks/{hid}").json() == {"ok": True}
    assert hid not in {h["id"] for h in client.get("/api/feed/settings").json()["hooks"]}


def test_webhook_rate_limit(client, mx, monkeypatch):
    h = feedhooks.create("bursty", "generic", unsigned=True)
    monkeypatch.setattr(feedhooks, "RATE", 3)
    url = "/api/hooks/" + h["url"].rsplit("/", 1)[-1]
    client.cookies.clear()                                    # webhooks come from outside: no session
    assert client.get("/api/feed").status_code == 401
    codes = [client.post(url, json={"title": f"n{i}"}).status_code for i in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_cron_runs_go_to_the_feed(client, mx):
    from maxxing import crons
    ok = client.post("/api/crons", json={"name": "Nightly ok", "schedule": "0 3 * * *", "type": "shell",
                                          "command": "echo done"}).json()
    bad = client.post("/api/crons", json={"name": "Nightly bad", "schedule": "0 3 * * *", "type": "shell",
                                           "command": "echo oops >&2; exit 3"}).json()
    crons.run_job(ok["id"])
    crons.run_job(ok["id"])
    crons.run_job(bad["id"])
    evs = client.get("/api/feed", params={"source": "crons"}).json()["events"]
    fail = next(e for e in evs if e["level"] == "error")
    okrow = next(e for e in evs if e["level"] == "success")
    assert fail["title"] == "Cron failed: Nightly bad" and "oops" in fail["body"] and fail["url"] == f"/settings/crons?job={bad['id']}"
    assert okrow["title"] == "Cron jobs succeeded" and okrow["count"] == 2


def test_cli_post_reaches_the_api(client, mx, capsys):
    from maxxing import cli
    assert cli.main(["feed", "post", "Inbox: invoice from ACME", "--source", "mail", "--level", "warning",
                     "--dedupe", "m1"]) == 0
    assert cli.main(["feed", "post", "Inbox: invoice from ACME", "--source", "mail", "--dedupe", "m1"]) == 0
    assert "duplicate" in capsys.readouterr().out
    evs = client.get("/api/feed", params={"source": "mail"}).json()["events"]
    assert len(evs) == 1 and evs[0]["level"] == "warning"


def test_signed_kinds_refuse_deliveries_without_secret(client, mx):
    import json as _json
    for kind in ("stripe", "shopify", "github"):
        h = client.post("/api/feed/hooks", json={"name": f"ns-{kind}", "kind": kind}).json()
        assert h["has_secret"] is False                        # creation stays possible (Stripe: secret comes later)
        url = "/api/hooks/" + h["url"].rsplit("/", 1)[-1]
        body = _json.dumps({"id": "evt_x", "type": "checkout.session.completed"}).encode()
        r = client.post(url, content=body)
        assert r.status_code == 401 and r.json()["error"] == "secret_required", kind
        assert client.post(url, content=body).status_code == 401
    evs = client.get("/api/feed", params={"source": "security"}).json()["events"]
    assert {e["title"] for e in evs} >= {"Webhook ns-stripe refused: no signing secret"}
    assert len([e for e in evs if "ns-stripe" in e["title"]]) == 1       # folded, not one row per call
    # once the secret is set, signed deliveries go through
    hid = next(h["id"] for h in client.get("/api/feed/settings").json()["hooks"] if h["name"] == "ns-github")
    url = "/api/hooks/" + client.patch(f"/api/feed/hooks/{hid}", json={"secret": "ghs"}).json()["url"].rsplit("/", 1)[-1]
    body = _json.dumps({"zen": "hi"}).encode()
    gs = "sha256=" + hmac.new(b"ghs", body, hashlib.sha256).hexdigest()
    assert client.post(url, content=body, headers={"X-Hub-Signature-256": gs, "X-GitHub-Event": "ping"}).status_code == 200


def test_sources_created_at_the_same_time_are_all_kept(mx):
    import threading
    errs = []

    def make(i):
        try:
            feedhooks.create(f"race{i}", "generic", f"s{i}")
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    threads = [threading.Thread(target=make, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    hooks = feedhooks.list_hooks()
    assert errs == [] and sorted(h["name"] for h in hooks) == sorted(f"race{i}" for i in range(12))
    assert all(h["has_secret"] for h in hooks)


def test_a_lone_surrogate_in_a_webhook_is_stored_not_a_500(client, mx):
    tok = feedhooks.create("gen", "generic", unsigned=True)["url"].rsplit("/", 1)[1]
    r = client.post(f"/api/hooks/{tok}", content=b'{"title": "a\\ud800b", "body": "x\\udfff"}',
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 200
    assert [e["title"] for e in feed.list_events()["events"]] == ["a?b"]


def test_a_damaged_entry_in_the_hook_secrets_does_not_break_the_others(client, mx):
    from maxxing import config
    h = feedhooks.create("good", "generic", unsigned=True)
    config.set_secret("feed_hooks", {"zz": "damaged", **feedhooks._store()})
    r = client.post(f"/api/hooks/{h['url'].rsplit('/', 1)[1]}", content=b'{"title": "x"}',
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 200
    assert [x["id"] for x in feedhooks.list_hooks()] == [h["id"]]


def test_a_deeply_nested_webhook_body_is_a_400(client, mx):
    tok = feedhooks.create("gen", "generic", unsigned=True)["url"].rsplit("/", 1)[1]
    assert feedhooks.deliver(tok, {}, b"[" * 200000) == (400, {"error": "bad_json"})


def test_stripe_timestamp_with_a_unicode_digit_is_a_401(client, mx):
    tok = feedhooks.create("stp", "stripe", "sek")["url"].rsplit("/", 1)[1]
    r = feedhooks.deliver(tok, {"Stripe-Signature": "t=²,v1=ab"}, b'{"type": "charge.succeeded"}')
    assert r == (401, {"error": "bad_signature"})


def test_webhook_payloads_of_an_unexpected_shape_are_a_400(client, mx):
    def signed(kind, body, event=""):
        tok = feedhooks.create(f"{kind}{len(feedhooks.list_hooks())}", kind, "sek")["url"].rsplit("/", 1)[1]
        if kind == "stripe":
            now = str(int(time.time()))
            sig = hmac.new(b"sek", f"{now}.".encode() + body, hashlib.sha256).hexdigest()
            return feedhooks.deliver(tok, {"Stripe-Signature": f"t={now},v1={sig}"}, body)
        sig = "sha256=" + hmac.new(b"sek", body, hashlib.sha256).hexdigest()
        return feedhooks.deliver(tok, {"X-Hub-Signature-256": sig, "X-GitHub-Event": event}, body)
    bad = (400, {"error": "bad_payload"})
    assert signed("stripe", b'{"type": "charge.succeeded", "id": "e1", "data": {"object": "x"}}') == bad
    assert signed("github", b'{"pull_request": {"user": null, "title": "x"}, "action": "opened"}', "pull_request") == bad
    assert signed("github", b'{"ref": "refs/heads/m", "commits": [1]}', "push") == bad
    assert feed.list_events()["events"] == []


def test_webhook_fields_of_another_type_are_text_not_a_500(client, mx):
    import base64

    def signed(kind, body, headers):
        tok = feedhooks.create(f"{kind}{len(feedhooks.list_hooks())}", kind, "sek")["url"].rsplit("/", 1)[1]
        mac = hmac.new(b"sek", body, hashlib.sha256)
        if kind == "stripe":
            now = str(int(time.time()))
            sig = hmac.new(b"sek", f"{now}.".encode() + body, hashlib.sha256).hexdigest()
            headers = {"Stripe-Signature": f"t={now},v1={sig}", **headers}
        elif kind == "shopify":
            headers = {"X-Shopify-Hmac-Sha256": base64.b64encode(mac.digest()).decode(), **headers}
        else:
            headers = {"X-Hub-Signature-256": "sha256=" + mac.hexdigest(), **headers}
        return feedhooks.deliver(tok, headers, body)
    shop = b'{"name": "#1", "total_price": "10", "currency": "eur", "email": 5}'
    assert signed("shopify", shop, {"X-Shopify-Topic": "orders/create"})[0] == 200
    gh = b'{"pull_request": {"user": {"login": "a"}, "title": "x", "html_url": 5}, "action": "opened"}'
    assert signed("github", gh, {"X-GitHub-Event": "pull_request"})[0] == 200
    big = b'{"type": "checkout.session.completed", "id": "e2", "data": {"object": {"amount_total": 1' + b"0" * 400 + b'}}}'
    assert signed("stripe", big, {})[0] == 200
    events = feed.list_events()["events"]
    assert len(events) == 3 and "5" in [e["body"] for e in events]


def test_an_unreadable_feed_db_is_set_aside_and_replaced(mx):
    path = feed.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"this is not a database" * 100)
    feed._ready.discard(str(path))
    assert feed.post("after the crash")["title"] == "after the crash"
    assert [e["title"] for e in feed.list_events()["events"]] == ["after the crash"]
    kept = list(path.parent.glob("feed.db.damaged-*"))
    assert len(kept) == 1 and kept[0].read_bytes().startswith(b"this is not a database")


def test_a_passing_database_error_never_sets_a_good_feed_aside(mx, monkeypatch):
    """A lock timeout, a full disk or too many open files on the first open is raised, the feed stays."""
    assert feed.post("kept")["title"] == "kept"
    path = feed.db_path()
    feed._ready.discard(str(path))
    real = feed._open

    def busy(*a):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(feed, "_open", busy)
    with pytest.raises(sqlite3.OperationalError):
        feed._conn()
    monkeypatch.setattr(feed, "_open", real)
    assert not list(path.parent.glob("feed.db.damaged-*"))
    assert [e["title"] for e in feed.list_events()["events"]] == ["kept"]


def test_a_writer_that_failed_on_the_old_damaged_feed_does_not_set_the_new_one_aside(mx, monkeypatch):
    """Two writers hit a damaged feed.db: the first replaced it with a fresh base and posted; the second, which
    had failed on the old file, must open the new one instead of setting it (and its events) aside too."""
    assert feed.post("accepted")["title"] == "accepted"
    path = feed.db_path()
    feed._ready.discard(str(path))
    real, calls = feed._open, []

    def stale(*a):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.DatabaseError("file is not a database")
        return real(*a)
    monkeypatch.setattr(feed, "_open", stale)
    feed._conn().close()
    monkeypatch.setattr(feed, "_open", real)
    assert not list(path.parent.glob("feed.db.damaged-*"))
    assert [e["title"] for e in feed.list_events()["events"]] == ["accepted"]


def test_damaged_copies_set_aside_in_the_same_second_are_all_kept(mx):
    path = feed.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    for n in range(2):
        path.write_bytes(b"broken %d " % n * 100)
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        feed._ready.discard(str(path))
        feed._conn().close()
    kept = sorted(p.read_bytes()[:8] for p in path.parent.glob("feed.db.damaged-*") if not p.name.endswith(("-wal", "-shm")))
    assert kept == [b"broken 0", b"broken 1"]


def test_event_ids_too_big_for_sqlite_are_not_a_500(client, mx):
    ev = client.post("/api/feed", json={"title": "kept"}).json()["event"]
    big = 10**30
    r = client.get("/api/feed", params={"before": big})
    assert r.status_code == 200 and [e["id"] for e in r.json()["events"]] == [ev["id"]]
    assert client.post("/api/feed/read", json={"ids": [big, ev["id"]]}).status_code == 200
    assert client.delete(f"/api/feed/{big}").status_code < 500
    assert feed.get(big) is None and feed.get(ev["id"])["read"] is True


def test_stripe_timestamp_with_thousands_of_digits_is_a_401(client, mx):
    tok = feedhooks.create("stp", "stripe", "sek")["url"].rsplit("/", 1)[1]
    r = feedhooks.deliver(tok, {"Stripe-Signature": "t=" + "9" * 5000 + ",v1=ab"}, b'{"type": "charge.succeeded"}')
    assert r == (401, {"error": "bad_signature"})


def test_source_counts_are_not_recomputed_while_the_feed_is_unchanged(client, mx, monkeypatch):
    feed.post("a", source="custom")
    feed.post("b", source="github")
    calls = []
    real = feed._aggregate
    monkeypatch.setattr(feed, "_aggregate", lambda c, cutoff: calls.append(1) or real(c, cutoff))
    for _ in range(3):
        assert client.get("/api/feed").json()["unread"] == 2
        assert client.get("/api/feed/settings").status_code == 200
    assert len(calls) == 1                                # one count of the whole journal, not one per request
    feed.post("c", source="github")
    assert {s["source"]: s["total"] for s in client.get("/api/feed").json()["sources"]}["github"] == 2
    feed.mark_read(everything=True)
    assert client.get("/api/feed").json()["unread"] == 0
    assert len(calls) == 3


def test_the_feed_filtered_by_source_is_read_in_index_order(client, mx):
    feed.post("one", "", "info", "crons")
    with feed._conn() as c:
        for where, args in (("source=?", ("crons",)), ("source=? AND id<?", ("crons", 10))):
            plan = " ".join(r[-1] for r in c.execute(
                f"EXPLAIN QUERY PLAN SELECT * FROM events WHERE {where} ORDER BY id DESC LIMIT 51", args))
            assert "TEMP B-TREE" not in plan and "events_src_id" in plan, plan


def test_the_alert_of_the_same_group_is_found_through_its_index(client, mx):
    feed.post("one", "", "error", "crons", group="job:a")
    with feed._conn() as c:
        plan = " ".join(r[-1] for r in c.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM events WHERE source=? AND grp=? AND read=0 AND level=? AND +at>? "
            "AND resolved IS NULL ORDER BY id DESC LIMIT 1", ("crons", "job:a", "error", 0)))
        assert "events_grp" in plan and "TEMP B-TREE" not in plan, plan


def test_the_pending_count_is_kept_indexed_and_left_out_of_later_pages(client, mx, monkeypatch):
    for n in range(3):
        feed.post(f"plain {n}")
    ev = feed.post("Disk full", "", "error", "health", ref="health:d", actions=[{"id": "seen"}])
    with feed._conn() as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"events_agent", "events_pending"} <= names
        plan = " ".join(r[-1] for r in c.execute(
            f"EXPLAIN QUERY PLAN SELECT COUNT(*) FROM events WHERE at>? AND {feed._PENDING}", (0,)))
        assert "events_pending" in plan
        plan = " ".join(r[-1] for r in c.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM events WHERE agent=? AND resolved IS NULL", ("a",)))
        assert "events_agent" in plan
    calls = []
    real = feed._kept
    monkeypatch.setattr(feed, "_kept", lambda name, fn: real(name, lambda c: calls.append(name) or fn(c)))
    for _ in range(3):
        assert client.get("/api/feed", params={"limit": 2}).json()["pending"] == 1
    assert calls.count("pending") == 1                     # counted once while the feed is unchanged
    page = client.get("/api/feed", params={"limit": 2, "before": ev["id"]}).json()
    assert "pending" not in page and len(page["events"]) == 2      # "Load more": no count
    feed.act(ev["id"], "seen")
    assert client.get("/api/feed").json()["pending"] == 0 and calls.count("pending") == 2


def test_a_hook_secret_that_is_not_utf8_is_refused(client):
    h = {"content-type": "application/json"}
    r = client.post("/api/feed/hooks", content=json.dumps({"name": "s", "kind": "generic", "secret": "a\ud800"}), headers=h)
    assert r.status_code == 400 and r.json()["error"] == "bad_secret"
    assert feedhooks.list_hooks() == []
    hid = client.post("/api/feed/hooks", json={"name": "s", "kind": "generic", "unsigned": True}).json()["id"]
    assert client.patch(f"/api/feed/hooks/{hid}", content=json.dumps({"secret": "\ud800"}), headers=h).status_code == 400
    assert client.patch(f"/api/feed/hooks/{hid}", json={"secret": "ok"}).json()["has_secret"] is True


def test_the_number_of_source_rules_is_capped(client):
    rules = {f"src{i}": "loud" for i in range(201)}
    r = client.put("/api/feed/settings", json={"rules": rules})
    assert r.status_code == 400 and r.json()["error"] == "too_many_rules"
    assert feed.settings()["rules"] == {}
    rules.pop("src0")
    assert client.put("/api/feed/settings", json={"rules": rules}).status_code == 200
    assert len(feed.settings()["rules"]) == 200


def test_feed_read_with_a_lone_surrogate_source_is_not_a_500(client, mx):
    # "\ud800" is valid JSON but not UTF-8: SQLite raised UnicodeEncodeError (a 500); post() already cleans it
    client.post("/api/feed", json={"title": "kept", "source": "shop"})
    r = client.post("/api/feed/read", content=b'{"source": "\\ud800"}', headers={"content-type": "application/json"})
    assert r.status_code == 200 and r.json()["unread"] == 1, r.text


def test_an_action_id_with_a_trailing_newline_is_refused():
    with pytest.raises(feed.FeedError):
        feed.post("Bad", actions=[{"id": "fix\n"}])


def test_feed_list_with_a_lone_surrogate_source_is_not_a_500(client, mx):
    assert feed.list_events(source="a\ud800")["events"] == []
    assert client.get("/api/feed", params={"source": "a%ED%A0%80"}).status_code == 200


def test_watch_id_changes_on_a_grouped_event_a_resolve_and_a_delete(mx):
    """Another process (a cron) grouping, resolving or deleting events left MAX(id)+SUM(read) unchanged."""
    a = feed.post("Down", "", "error", "health", group="g", ref="h:1", actions=[{"id": "seen"}])
    seen = [feed.watch_id()]
    feed.post("Down", "", "error", "health", group="g", ref="h:1", actions=[{"id": "seen"}])   # grouped: count 2
    seen.append(feed.watch_id())
    feed.resolve("h:1")
    seen.append(feed.watch_id())
    feed.post("Other", source="custom")
    seen.append(feed.watch_id())
    feed.delete(a["id"])
    seen.append(feed.watch_id())
    assert all(x != y for x, y in zip(seen, seen[1:])), seen


def test_clean_url_refuses_whitespace_that_browsers_strip_into_another_site():
    assert feed._clean_url("/\t/evil.com") == ""
    assert feed._clean_url("/\n/evil.com") == "" and feed._clean_url("//evil.com") == ""
    assert feed._clean_url("/sessions?x=1") == "/sessions?x=1" and feed._clean_url("https://a.b/c") == "https://a.b/c"


def test_terminal_escapes_never_reach_the_stored_event(mx):
    e = feed.post("hi \x1b]0;PWNED\x07\x1b[2J x\x9b", body="line\n\tnext\x1b[31m red\x00")
    assert "\x1b" not in e["title"] and "\x07" not in e["title"] and "\x9b" not in e["title"]
    assert e["title"] == "hi ]0;PWNED[2J x"
    assert e["body"] == "line\n\tnext[31m red"


def test_a_feed_db_damaged_inside_is_set_aside_on_the_next_write(mx):
    """A page broken after the header passes the open; every write then failed with "malformed" and the
    system notifications (crons, updates, sign-ins) were lost without a sound."""
    for i in range(300):
        feed.post(f"e{i}", body="z" * 500, notify=False)
    path = feed.db_path()
    c = sqlite3.connect(path)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()
    b = bytearray(path.read_bytes())
    b[8192:8192 + 4096] = b"\xff" * 4096
    path.write_bytes(bytes(b))
    assert feed.system("cron failed")["title"] == "cron failed"
    assert feed.post("after")["title"] == "after"
    assert [e["title"] for e in feed.list_events()["events"]] == ["after", "cron failed"]
    assert len([p for p in path.parent.glob("feed.db.damaged-*") if not p.name.endswith(("-wal", "-shm"))]) == 1


@pytest.mark.parametrize("kw", [{"actions": {"x": 1}}, {"actions": 5}, {"actions": "abc"}, {"hops": "x"},
                                {"hops": float("inf")}, {"hops": [1]}])
def test_actions_or_hops_of_the_wrong_type_are_a_feed_error(mx, kw):
    with pytest.raises(feed.FeedError) as e:
        feed.post("x", notify=False, **kw)
    assert e.value.status == 400


def test_huge_hops_are_bounded(mx):
    assert feed.post("x", notify=False, hops=10**30)["hops"] == 1000


def test_mark_all_as_read_leaves_the_events_that_came_after_the_page(client, mx):
    feed.post("Shown", source="shop")
    upto = max(e["id"] for e in client.get("/api/feed").json()["events"])   # what the page shows
    late = feed.post("Came after", source="shop")                       # never shown before the click
    assert client.post("/api/feed/read", json={"all": True, "upto": upto}).json()["unread"] == 1
    assert client.post("/api/feed/read", json={"source": "shop", "upto": upto}).json()["unread"] == 1
    assert not feed.get(late["id"])["read"]
    assert client.post("/api/feed/read", json={"all": True}).json()["unread"] == 0


def test_upto_marks_a_grouped_event_bumped_after_the_page_loaded(client):
    a = feed.post("disk", "1", level="warning", source="mon", group="g")
    feed.post("other", "x", source="mon")
    shown = client.get("/api/feed").json()["events"]                           # what the page shows
    upto, upto_at = max(e["id"] for e in shown), max(e["at"] for e in shown)
    time.sleep(0.01)
    feed.post("disk", "2 (new)", level="warning", source="mon", group="g")   # repeated: same id, newer date
    ida = a["id"] if isinstance(a, dict) else a
    assert feed.get(ida)["count"] == 2
    r = client.post("/api/feed/read", json={"all": True, "upto": upto, "upto_at": upto_at})
    assert r.status_code == 200 and r.json()["unread"] == 1
    assert not feed.get(ida)["read"]                                         # the repeat never seen stays unread


def test_mark_all_as_read_reaches_a_grouped_alert_repeated_before_the_page_loaded(mx):
    # the repeat keeps its old id with the newest date: the page must show it, or upto_at leaves it unread
    alert = feed.post("Disk full", level="warning", source="system", group="disk", notify=False)
    for i in range(30):
        feed.post(f"sale {i}", source="shop", notify=False)
    time.sleep(0.01)
    feed.post("Disk full", level="warning", source="system", group="disk", notify=False)
    shown = feed.list_events(limit=30)["events"]
    assert shown[0]["id"] == alert["id"]                                     # newest date first
    upto, upto_at = max(e["id"] for e in shown), max(e["at"] for e in shown)
    assert feed.mark_read(everything=True, upto=upto, upto_at=upto_at) == 0


def test_pages_follow_the_date_order_without_gaps_or_repeats(mx):
    alert = feed.post("Disk full", level="warning", source="system", group="disk", notify=False)
    for i in range(7):
        feed.post(f"sale {i}", source="shop", notify=False)
    time.sleep(0.01)
    feed.post("Disk full", level="warning", source="system", group="disk", notify=False)
    seen, before = [], None
    while True:
        page = feed.list_events(limit=3, before=before)
        seen += [e["id"] for e in page["events"]]
        if not page["more"]:
            break
        before = page["events"][-1]["id"]
    assert len(seen) == len(set(seen)) == 8 and seen[0] == alert["id"]
    ats = [feed.get(i)["at"] for i in seen]
    assert ats == sorted(ats, reverse=True)


def test_dedupe_key_folded_into_a_group_is_kept(mx):
    # a script reposting the same orders each run: a key that only grew a group row must not grow it again
    assert feed.post("Order 1", source="shop", dedupe="o1", group="orders", notify=False)
    assert feed.post("Order 2", source="shop", dedupe="o2", group="orders", notify=False)["count"] == 2
    assert feed.post("Order 2", source="shop", dedupe="o2", group="orders", notify=False) is None
    assert feed.post("Order 1", source="shop", dedupe="o1", group="orders", notify=False) is None
    assert feed.post("Order 2", source="shop", dedupe="o2", notify=False) is None     # without the group too
    assert feed.post("Order 2", source="other", dedupe="o2", group="orders", notify=False)   # per source
    assert [e["count"] for e in feed.list_events(source="shop")["events"]] == [2]


def test_same_group_posted_by_several_processes_is_one_row(mx):
    """The server, `maxxing feed` and the crons post the same grouped alert at once: one row "x N", not one each."""
    import os
    import subprocess
    import sys
    feed.list_events()                                   # the base exists before the race
    start = time.time() + 2
    code = ("import time\nfrom maxxing import feed\n"
            f"time.sleep(max(0, {start} - time.time()))\n"
            "for _ in range(20):\n"
            "    feed.post('Job failed', level='error', source='crons', group='job-y', notify=False)\n")
    env = {**os.environ, "MAXXING_STATE": str(mx["state"])}
    procs = [subprocess.Popen([sys.executable, "-c", code], env=env, cwd=Path(feed.__file__).parent.parent)
             for _ in range(4)]
    assert all(p.wait(60) == 0 for p in procs)
    c = sqlite3.connect(feed.db_path())
    rows = c.execute("SELECT id, count FROM events WHERE grp='job-y'").fetchall()
    c.close()
    assert len(rows) == 1 and rows[0][1] == 80, rows


def test_event_posted_after_the_clock_stepped_back_is_first_and_marked_read(mx, monkeypatch):
    for i in range(5):
        feed.post(f"sale {i}", source="shop", notify=False)
    real = time.time
    monkeypatch.setattr(feed.time, "time", lambda: real() - 120)     # NTP steps the clock back 2 min
    late = feed.post("Backup failed", level="error", source="system", notify=False)
    monkeypatch.setattr(feed.time, "time", real)
    shown = feed.list_events(limit=3)["events"]
    assert shown[0]["id"] == late["id"]
    assert feed.mark_read(everything=True, upto=max(e["id"] for e in shown),
                          upto_at=max(e["at"] for e in shown)) == 0


def test_feed_filtered_by_source_is_read_in_index_order(mx):
    """A source with 200,000 events: each page of its filter must not sort the whole source (USE TEMP B-TREE)."""
    feed.post("first", source="shop", notify=False)
    seen = []
    real = feed._conn

    def tracing():
        c = real()
        c.set_trace_callback(seen.append)
        return c
    feed._conn = tracing
    try:
        first = feed.list_events(source="shop")["events"]
        feed.list_events(source="shop", before=first[-1]["id"])
        feed.mark_read(source="shop", upto=first[0]["id"], upto_at=first[0]["at"])
    finally:
        feed._conn = real
    queries = [q for q in seen if q.startswith("SELECT * FROM events WHERE") and "source='shop'" in q]
    assert len(queries) == 2
    c = sqlite3.connect(feed.db_path())
    for q in queries:
        plan = " ".join(r[3] for r in c.execute("EXPLAIN QUERY PLAN " + q))
        assert "TEMP B-TREE" not in plan, plan
    # Mark all as read of the source still goes through its unread ones, not the whole source by date
    marks = [q for q in seen if q.startswith("UPDATE events SET read=1")]
    assert len(marks) == 1
    plan = " ".join(r[3] for r in c.execute("EXPLAIN QUERY PLAN " + marks[0]))
    assert "events_src " in plan + " ", plan
    c.close()


def test_load_more_cursor_keeps_the_date_shown_when_its_alert_repeats(client, mx):
    """The last alert of page 1 repeated before Load more: page 2 must go on after it, not start page 1 again."""
    for i in range(3):
        feed.post(f"sale {i}", source="shop", notify=False)
    g = feed.post("Disk full", level="warning", source="system", group="disk", notify=False)
    time.sleep(0.01)
    for i in range(3, 5):
        feed.post(f"sale {i}", source="shop", notify=False)
    p1 = client.get("/api/feed", params={"limit": 3}).json()["events"]
    last = p1[-1]
    assert last["id"] == g["id"]
    time.sleep(0.01)
    feed.post("Disk full", level="warning", source="system", group="disk", notify=False)   # repeats meanwhile
    p2 = client.get("/api/feed", params={"limit": 3, "before": last["id"], "before_at": repr(last["at"])}).json()
    assert {e["id"] for e in p1}.isdisjoint(e["id"] for e in p2["events"])
    assert [e["title"] for e in p2["events"]] == ["sale 2", "sale 1", "sale 0"]
    # an older client sends the id alone: still accepted
    old = client.get("/api/feed", params={"limit": 3, "before": p2["events"][0]["id"]}).json()["events"]
    assert [e["title"] for e in old] == ["sale 1", "sale 0"]


def test_mark_all_read_reads_the_open_alerts_at_once(mx, monkeypatch):
    """Mark all as read with many open alerts: not one connection and one settings read per alert (3,000 = 4 s)."""
    for i in range(30):
        feed.post(f"Request {i}", source="agents", ref=f"x:{i}", actions=[{"id": "ok"}], notify=False)
    calls = {"get": 0, "settings": 0}
    real_get, real_settings = feed.get, feed.settings
    monkeypatch.setattr(feed, "get", lambda i: calls.__setitem__("get", calls["get"] + 1) or real_get(i))
    monkeypatch.setattr(feed, "settings", lambda: calls.__setitem__("settings", calls["settings"] + 1)
                        or real_settings())
    out = []
    monkeypatch.setattr(feed, "_alert_out", lambda ev, new, s=None: out.append(ev) or True)
    assert feed.mark_read(everything=True) == 0
    assert sorted(e["title"] for e in out) == sorted(f"Request {i}" for i in range(30))
    assert all(e["read"] == 1 for e in out)
    assert calls["get"] == 0 and calls["settings"] <= 1, calls
