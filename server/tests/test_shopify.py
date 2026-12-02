import datetime as dt
import json
import time
from zoneinfo import ZoneInfo

import httpx

from maxxing import shopify, vault


def _order(name, days_ago, total, fulfilled=False, today=dt.date(2026, 10, 12)):
    d = today - dt.timedelta(days=days_ago)
    return {"node": {"name": name, "createdAt": f"{d.isoformat()}T10:00:00Z", "cancelledAt": None,
                     "displayFulfillmentStatus": "FULFILLED" if fulfilled else "UNFULFILLED",
                     "totalPriceSet": {"shopMoney": {"amount": str(total), "currencyCode": "EUR"}}}}


def test_build_card_figures():
    data = {"shop": "My Coffee Shop", "currency": "EUR", "orders": [
        {"name": "#1050", "at": "2026-10-12T09:00:00Z", "total": 42.0, "fulfilled": False},
        {"name": "#1049", "at": "2026-10-12T08:00:00Z", "total": 18.0, "fulfilled": True},
        {"name": "#1040", "at": "2026-10-09T08:00:00Z", "total": 40.0, "fulfilled": True},
        {"name": "#1030", "at": "2026-10-01T08:00:00Z", "total": 50.0, "fulfilled": True},
    ]}
    c = shopify.build_card(data, dt.date(2026, 10, 12), ZoneInfo("UTC"))
    stats = {s["label"]: s for s in c["blocks"][0]["items"]}
    assert stats["Revenue today"]["value"] == "60 €" and stats["Orders today"]["value"] == 2
    assert stats["To ship"]["value"] == 1 and stats["Last 7 days"]["value"] == "100 €"
    assert stats["Last 7 days"]["delta"] == "+100 %"                    # 100 vs 50 the week before
    pts = c["blocks"][1]["series"][0]["points"]
    assert len(pts) == 14 and pts[-1] == ["2026-10-12", 60.0]
    assert [i["title"] for i in c["blocks"][2]["items"]] == ["#1050", "#1049", "#1040", "#1030"]


def test_card_needs_connection_then_fetches(mx, monkeypatch):
    shopify._cache.update(at=0, key=None, card=None)
    c = shopify.card()
    assert "SHOPIFY_STORE" in c["blocks"][1]["text"]
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "shpat_test")
    seen = []

    def handler(req: httpx.Request):
        seen.append((str(req.url), req.headers.get("X-Shopify-Access-Token"), json.loads(req.content)["variables"]))
        page2 = json.loads(req.content)["variables"]["after"] == "c1"
        return httpx.Response(200, json={"data": {"shop": {"name": "My Coffee Shop", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": not page2, "endCursor": "c1"},
            "edges": [_order("#2", 0, 30)] if page2 else [_order("#1", 0, 12, True)]}}})
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    c = shopify.card(force=True)
    assert c["title"] == "Shopify · My Coffee Shop" and len(seen) == 2              # paginated
    assert seen[0][0] == "https://myshop.myshopify.com/admin/api/2025-01/graphql.json" and seen[0][1] == "shpat_test"
    assert seen[0][2]["q"].startswith("created_at:>=")
    assert shopify.card()["title"] == c["title"] and len(seen) == 2                # cached


def test_refused_token_is_a_readable_error(mx, monkeypatch):
    shopify._cache.update(at=0, key=None, card=None)
    vault.put("SHOPIFY_STORE", "https://myshop.myshopify.com/")
    vault.put("SHOPIFY_ADMIN_TOKEN", "bad")
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(401)), **kw))
    c = shopify.card(force=True)
    assert c["status"] == "error" and "refused the token" in c["blocks"][0]["text"] and "myshop.myshopify.com:" in c["blocks"][0]["text"]


def test_a_malformed_answer_is_a_readable_error(mx, monkeypatch):
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "shpat_test")
    real = httpx.Client
    answers = {
        "html": httpx.Response(200, text="<html>proxy</html>"),
        "list": httpx.Response(200, json=[1, 2]),
        "null_date": httpx.Response(200, json={"data": {"shop": {"name": "S", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": False}, "edges": [{"node": {"name": None, "createdAt": None}}]}}}),
    }
    for name, answer in answers.items():
        shopify._cache.update(at=0, key=None, card=None)
        monkeypatch.setattr(shopify.httpx, "Client",
                            lambda answer=answer, **kw: real(transport=httpx.MockTransport(lambda r: answer), **kw))
        c = shopify.card(force=True)
        if name == "null_date":
            assert c["title"] == "Shopify · S" and c["blocks"][2]["items"][0]["subtitle"] == ""
        else:
            assert c["status"] == "error" and "unreadable answer" in c["blocks"][0]["text"], name


def test_a_window_with_too_many_orders_says_it_is_incomplete(mx, monkeypatch):
    shopify._cache.update(at=0, key=None, card=None)
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "shpat_test")
    calls = []

    def handler(req: httpx.Request):
        calls.append(1)
        return httpx.Response(200, json={"data": {"shop": {"name": "Big", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": True, "endCursor": f"c{len(calls)}"},
            "edges": [_order(f"#{len(calls)}-{i}", 0, 1) for i in range(250)]}}})
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    c = shopify.card(force=True)
    assert len(calls) == shopify.MAX_PAGES and c["status"] == "warn"
    assert f"latest {250 * shopify.MAX_PAGES} orders" in c["blocks"][-1]["text"]
    calls.clear()
    monkeypatch.setattr(shopify, "MAX_PAGES", 3)
    data = shopify.fetch("myshop.myshopify.com", "shpat_test", dt.date(2026, 10, 1))
    assert data["truncated"] is True and len(data["orders"]) == 750


def test_odd_shapes_in_the_answer_are_skipped_not_a_500(mx, monkeypatch):
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "shpat_test")
    real = httpx.Client
    good = {"node": {"name": "#1", "createdAt": "2026-10-12T10:00:00Z", "totalPriceSet": {"shopMoney": {"amount": "5"}}}}
    shapes = [
        {"data": {"shop": "S", "orders": {"edges": ["text", good]}}},
        {"data": {"shop": {"name": "S"}, "orders": [1, 2]}},
        {"data": [], "extensions": {}},
        {"data": {"orders": {"edges": [{"node": {"totalPriceSet": {"shopMoney": {"amount": "abc"}}}}, good]}}},
        {"data": {"orders": {"edges": [{"node": {"totalPriceSet": {"shopMoney": {"amount": "nan"}}}}]}}},
        {"data": {"orders": {"edges": [{"node": "x"}, {"node": {"totalPriceSet": "x"}}], "pageInfo": "x"}}},
    ]
    for body in shapes:
        shopify._cache.update(at=0, key=None, card=None)
        monkeypatch.setattr(shopify.httpx, "Client",
                            lambda body=body, **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)), **kw))
        c = shopify.card(force=True)
        assert c["title"].startswith("Shopify"), body
        assert "nan" not in str(c).lower(), body


def test_an_error_is_cached_for_a_short_while(mx, monkeypatch):
    shopify._cache.update(at=0, key=None, card=None)
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "bad")
    real = httpx.Client
    calls = []

    def handler(r):
        calls.append(1)
        return httpx.Response(401)
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert shopify.card()["status"] == "error"
    assert shopify.card()["status"] == "error"
    assert len(calls) == 1
    shopify._cache.update(at=time.time() - shopify.ERROR_CACHE_S - 1)
    shopify.card()
    assert len(calls) == 2


def test_latest_order_time_uses_the_configured_timezone():
    data = {"shop": "My Coffee Shop", "currency": "EUR", "orders": [
        {"name": "#1050", "at": "2026-10-12T22:30:00Z", "total": 42.0, "fulfilled": True}]}
    c = shopify.build_card(data, dt.date(2026, 10, 13), ZoneInfo("Europe/Paris"))
    # 22:30 UTC is 00:30 the next day in Paris, the day the counters count it on
    assert c["blocks"][0]["items"][1]["value"] == 1
    assert c["blocks"][2]["items"][0]["subtitle"] == "2026-10-13 00:30"


def test_a_next_page_without_a_new_cursor_is_not_counted_again(monkeypatch):
    calls = []

    def handler(req: httpx.Request):
        calls.append(json.loads(req.content)["variables"]["after"])
        cursor = None if len(calls) == 1 else "same"
        return httpx.Response(200, json={"data": {"shop": {"name": "S", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": True, "endCursor": cursor}, "edges": [_order(f"#{len(calls)}", 0, 5)]}}})
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    data = shopify.fetch("myshop.myshopify.com", "shpat_test", dt.date(2026, 10, 1))
    assert len(data["orders"]) == 1 and data["truncated"] is True and len(calls) == 1
    calls.clear()

    def repeat(req: httpx.Request):
        calls.append(1)
        return httpx.Response(200, json={"data": {"shop": {"name": "S", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": True, "endCursor": "same"}, "edges": [_order(f"#{len(calls)}", 0, 5)]}}})
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(repeat), **kw))
    data = shopify.fetch("myshop.myshopify.com", "shpat_test", dt.date(2026, 10, 1))
    assert len(data["orders"]) == 2 and len(calls) == 2


def test_the_cached_card_follows_a_language_change(mx, monkeypatch):
    from maxxing import config
    shopify._cache.update(at=0, key=None, card=None)
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "shpat_test")
    calls = []

    def handler(req: httpx.Request):
        calls.append(1)
        return httpx.Response(200, json={"data": {"shop": {"name": "S", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": False}, "edges": [_order("#1", 0, 5)]}}})
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    config.update_config(language="en")
    en = shopify.card()["blocks"][0]["items"][0]["label"]
    config.update_config(language="fr")
    fr = shopify.card()["blocks"][0]["items"][0]["label"]
    assert en == "Revenue today" and fr == shopify._T["fr"]["Revenue today"] and len(calls) == 2
    assert shopify.card()["blocks"][0]["items"][0]["label"] == fr and len(calls) == 2       # still cached per language


def test_huge_amounts_never_put_inf_in_the_card():
    data = {"shop": "S", "currency": "EUR", "orders": [
        {"name": f"#{i}", "at": "2026-10-12T09:00:00Z", "total": shopify._amount("1e308"), "fulfilled": True}
        for i in range(2)] + [{"name": "#3", "at": "2026-10-12T08:00:00Z", "total": shopify._amount("12.5"),
                               "fulfilled": True}]}
    c = shopify.build_card(data, dt.date(2026, 10, 12), ZoneInfo("UTC"))
    json.dumps(c, allow_nan=False)
    assert c["blocks"][1]["series"][0]["points"][-1] == ["2026-10-12", 12.5]


def test_an_unknown_timezone_falls_back_to_utc(mx, monkeypatch):
    from maxxing import config
    shopify._cache.update(at=0, key=None, card=None)
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "shpat_test")
    real_load = config.load_config
    monkeypatch.setattr(config, "load_config", lambda *a, **k: {**real_load(*a, **k), "timezone": "Europe/Pariss"})

    def handler(req: httpx.Request):
        return httpx.Response(200, json={"data": {"shop": {"name": "S", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": False}, "edges": []}}})
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert shopify.card(force=True)["title"] == "Shopify · S"


def test_concurrent_refreshes_on_a_cold_cache_fetch_the_store_once(mx, monkeypatch):
    import threading
    shopify._cache.update(at=0, key=None, card=None)
    vault.put("SHOPIFY_STORE", "myshop.myshopify.com")
    vault.put("SHOPIFY_ADMIN_TOKEN", "shpat_test")
    calls = []

    def handler(r):
        calls.append(1)
        time.sleep(0.3)
        return httpx.Response(200, json={"data": {"shop": {"name": "Shop", "currencyCode": "EUR"}, "orders": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "edges": []}}})
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    cards = []
    threads = [threading.Thread(target=lambda: cards.append(shopify.card())) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(cards) == 8 and all(c["title"] == "Shopify · Shop" for c in cards)
    assert len(calls) == 1


def test_a_date_at_the_edge_of_the_calendar_is_skipped_not_a_500():
    # 0001-01-01 at +14:00 is still 31 Dec of year 0 in UTC: astimezone raises OverflowError, not ValueError
    data = {"shop": "S", "currency": "EUR", "orders": [
        {"name": "#1", "at": "0001-01-01T00:00:00+14:00", "total": 5.0, "fulfilled": True},
        {"name": "#2", "at": "2026-10-12T09:00:00Z", "total": 7.0, "fulfilled": True}]}
    c = shopify.build_card(data, dt.date(2026, 10, 12), ZoneInfo("UTC"))
    assert c["blocks"][1]["series"][0]["points"][-1] == ["2026-10-12", 7.0]
    assert shopify._local_time("0001-01-01T00:00:00+14:00", ZoneInfo("UTC")) == "0001-01-01 00:00"
