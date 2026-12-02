"""Built-in Shopify widget: today's sales, orders to ship, 14-day revenue, latest orders.

Connect a store with two keys in Settings -> Keys (the vault):
  SHOPIFY_STORE         the shop domain, e.g. myshop.myshopify.com
  SHOPIFY_ADMIN_TOKEN   an Admin API access token (shpat_...) with the read_orders scope
The Admin GraphQL API is read-only here. Results are cached CACHE_S seconds.
MAXXING_SHOPIFY_API overrides the base URL (tests, demo).
"""
from __future__ import annotations

import datetime as dt
import math
import os
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from . import config

API_VERSION = "2025-01"
CACHE_S = 120
MAX_AMOUNT = 1e15                                        # above: a damaged amount; sums of such could reach inf (invalid JSON)
ERROR_CACHE_S = 30                                       # a failing store is not asked again at every refresh
DAYS = 14
MAX_PAGES = 20                                           # 250 orders a page: up to 5000 over the window
STORE_KEY, TOKEN_KEY = "SHOPIFY_STORE", "SHOPIFY_ADMIN_TOKEN"
QUERY = """query($q: String!, $after: String) {
  shop { name currencyCode }
  orders(first: 250, after: $after, sortKey: CREATED_AT, reverse: true, query: $q) {
    pageInfo { hasNextPage endCursor }
    edges { node { name createdAt displayFulfillmentStatus cancelledAt
      totalPriceSet { shopMoney { amount currencyCode } } } }
  }
}"""

_T = {"fr": {"Revenue today": "CA du jour", "Orders today": "Commandes du jour",
             "To ship": "À expédier", "Last 7 days": "7 derniers jours", "Revenue": "Chiffre d'affaires",
             "Latest orders": "Dernières commandes", "No order yet": "Aucune commande pour l'instant",
             "Connect your store": "Connecter votre boutique", "unfulfilled": "à expédier",
             "fulfilled": "expédiée", "vs previous 7 days": "vs 7 jours précédents",
             "Only the latest {n} orders are counted: older days and the 7-day comparison are incomplete.":
                 "Seules les {n} dernières commandes sont comptées : les jours plus anciens et la comparaison "
                 "sur 7 jours sont incomplets."}}
_T.update({
    "es": {"Revenue today": "Ingresos de hoy", "Orders today": "Pedidos de hoy",
           "To ship": "Por enviar", "Last 7 days": "Últimos 7 días", "Revenue": "Ingresos",
           "Latest orders": "Últimos pedidos", "No order yet": "Ningún pedido por ahora",
           "Connect your store": "Conecta tu tienda", "unfulfilled": "por enviar",
           "fulfilled": "enviado", "vs previous 7 days": "vs. 7 días anteriores",
           "Only the latest {n} orders are counted: older days and the 7-day comparison are incomplete.":
               "Solo se cuentan los últimos {n} pedidos: los días más antiguos y la comparación de 7 días "
               "están incompletos."},
    "de": {"Revenue today": "Umsatz heute", "Orders today": "Bestellungen heute",
           "To ship": "Zu versenden", "Last 7 days": "Letzte 7 Tage", "Revenue": "Umsatz",
           "Latest orders": "Neueste Bestellungen", "No order yet": "Noch keine Bestellung",
           "Connect your store": "Verbinde deinen Shop", "unfulfilled": "zu versenden",
           "fulfilled": "versendet", "vs previous 7 days": "ggü. den 7 Tagen davor",
           "Only the latest {n} orders are counted: older days and the 7-day comparison are incomplete.":
               "Nur die letzten {n} Bestellungen werden gezählt: Ältere Tage und der 7-Tage-Vergleich sind "
               "unvollständig."},
    "zh": {"Revenue today": "今日营收", "Orders today": "今日订单",
           "To ship": "待发货", "Last 7 days": "最近 7 天", "Revenue": "营收",
           "Latest orders": "最新订单", "No order yet": "暂无订单",
           "Connect your store": "连接你的店铺", "unfulfilled": "待发货",
           "fulfilled": "已发货", "vs previous 7 days": "对比前 7 天",
           "Only the latest {n} orders are counted: older days and the 7-day comparison are incomplete.":
               "只统计最近 {n} 笔订单：更早的日期和 7 天对比数据不完整。"},
    "ja": {"Revenue today": "今日の売上", "Orders today": "今日の注文",
           "To ship": "未発送", "Last 7 days": "過去 7 日間", "Revenue": "売上",
           "Latest orders": "最新の注文", "No order yet": "注文はまだありません",
           "Connect your store": "ストアを接続", "unfulfilled": "未発送",
           "fulfilled": "発送済み", "vs previous 7 days": "前の 7 日間との比較",
           "Only the latest {n} orders are counted: older days and the 7-day comparison are incomplete.":
               "集計されるのは最新の {n} 件の注文だけです。それより古い日と 7 日間の比較は不完全です。"},
})
_CONNECT = {
    "en": "Add **SHOPIFY_STORE** (`myshop.myshopify.com`) and **SHOPIFY_ADMIN_TOKEN** (Admin API token, "
          "`read_orders`) in [Settings → Keys](/settings/keys) — or ask Harness: *connect my Shopify store*.",
    "fr": "Ajoutez **SHOPIFY_STORE** (`maboutique.myshopify.com`) et **SHOPIFY_ADMIN_TOKEN** (token Admin API, "
          "`read_orders`) dans [Réglages → Clés](/settings/keys), ou demandez à Harness : *connecte ma boutique Shopify*.",
    "es": "Añade **SHOPIFY_STORE** (`mitienda.myshopify.com`) y **SHOPIFY_ADMIN_TOKEN** (token de la Admin API, "
          "`read_orders`) en [Ajustes → Claves](/settings/keys), o pídeselo a Harness: *conecta mi tienda Shopify*.",
    "de": "Füge **SHOPIFY_STORE** (`meinshop.myshopify.com`) und **SHOPIFY_ADMIN_TOKEN** (Admin-API-Token, "
          "`read_orders`) unter [Einstellungen → Schlüssel](/settings/keys) hinzu, oder bitte Harness: "
          "*verbinde meinen Shopify-Shop*.",
    "zh": "在[设置 → 密钥](/settings/keys)中添加 **SHOPIFY_STORE**（`myshop.myshopify.com`）和 "
          "**SHOPIFY_ADMIN_TOKEN**（Admin API 令牌，`read_orders`），或者直接对 Harness 说：*连接我的 Shopify 店铺*。",
    "ja": "[設定 → キー](/settings/keys) で **SHOPIFY_STORE**（`myshop.myshopify.com`）と "
          "**SHOPIFY_ADMIN_TOKEN**（Admin API トークン、`read_orders`）を追加するか、Harness に"
          "「*Shopify ストアを接続して*」と頼んでください。",
}
_cache: dict[str, Any] = {"at": 0.0, "key": None, "card": None, "ttl": CACHE_S}
_lock = threading.Lock()
_fetch_lock = threading.Lock()                           # one store fetch at a time: concurrent refreshes wait for it


def t(s: str) -> str:
    return _T.get(config.language(), {}).get(s, s)


def credentials() -> tuple[str, str]:
    from . import vault
    store = (vault.get(STORE_KEY) or "").strip().removeprefix("https://").strip("/")
    return store, (vault.get(TOKEN_KEY) or "").strip()


def configured() -> bool:
    store, token = credentials()
    return bool(store and token)


def _url(store: str) -> str:
    base = os.environ.get("MAXXING_SHOPIFY_API") or f"https://{store}"
    return f"{base.rstrip('/')}/admin/api/{API_VERSION}/graphql.json"


def _obj(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _amount(v: Any) -> float:
    try:
        f = float(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return f if math.isfinite(f) and abs(f) < MAX_AMOUNT else 0.0


def fetch(store: str, token: str, since: dt.date) -> dict[str, Any]:
    """-> {shop, currency, orders:[{name, at, total, fulfilled}], truncated} (raises RuntimeError with a readable
    reason). `truncated`: the window holds more than MAX_PAGES pages, the oldest orders are missing."""
    orders, after, shop, cur, truncated = [], None, store, "", False
    with httpx.Client(timeout=12) as c:
        for page_no in range(MAX_PAGES):
            try:
                r = c.post(_url(store), json={"query": QUERY, "variables": {"q": f"created_at:>={since.isoformat()}", "after": after}},
                           headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"})
            except httpx.HTTPError as e:
                raise RuntimeError(f"cannot reach {store} ({type(e).__name__})") from None
            if r.status_code in (401, 403):
                raise RuntimeError("the store refused the token (check SHOPIFY_ADMIN_TOKEN and the read_orders scope)")
            if r.status_code >= 400:
                raise RuntimeError(f"Shopify answered HTTP {r.status_code}")
            try:
                body = r.json()
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise RuntimeError("Shopify sent an unreadable answer")
            if body.get("errors"):
                raise RuntimeError(str(body["errors"])[:200])
            data = _obj(body.get("data"))
            shop_info = _obj(data.get("shop"))
            shop = str(shop_info.get("name") or shop)
            cur = str(shop_info.get("currencyCode") or cur)
            page = _obj(data.get("orders"))
            edges = page.get("edges")
            for e in edges if isinstance(edges, list) else []:
                n = _obj(_obj(e).get("node"))
                if not n or n.get("cancelledAt"):
                    continue
                money = _obj(_obj(n.get("totalPriceSet")).get("shopMoney"))
                orders.append({"name": str(n.get("name") or ""), "at": str(n.get("createdAt") or ""),
                               "total": _amount(money.get("amount")),
                               "fulfilled": n.get("displayFulfillmentStatus") == "FULFILLED"})
            info = _obj(page.get("pageInfo"))
            if not info.get("hasNextPage"):
                break
            nxt = info.get("endCursor")
            if not nxt or nxt == after:                # no way forward: asking again would count the same page twice
                truncated = True
                break
            truncated = page_no == MAX_PAGES - 1
            after = nxt
    return {"shop": shop, "currency": cur, "orders": orders, "truncated": truncated}


def _money(v: float, cur: str) -> str:
    sym = {"EUR": "€", "USD": "$", "GBP": "£"}.get(cur, "")
    s = f"{v:,.0f}" if v >= 1000 else f"{v:,.2f}".rstrip("0").rstrip(".")
    return f"{sym}{s}" if sym and cur != "EUR" else f"{s} {sym or cur}".strip()


def _local_time(at: str, tz: ZoneInfo) -> str:
    """'YYYY-MM-DD HH:MM' in the configured timezone, like the day counters (Shopify answers in UTC)."""
    try:
        return dt.datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(tz).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError):     # 0001-01-01T00:00+14:00 leaves the calendar
        return at[:16].replace("T", " ")


def build_card(data: dict[str, Any], today: dt.date, tz: ZoneInfo) -> dict:
    cur = data["currency"]
    by_day: dict[dt.date, float] = {today - dt.timedelta(days=i): 0.0 for i in range(DAYS)}
    count_today, to_ship = 0, 0
    for o in data["orders"]:
        try:
            d = dt.datetime.fromisoformat(o["at"].replace("Z", "+00:00")).astimezone(tz).date()
        except (ValueError, OverflowError):
            continue
        if d in by_day:
            by_day[d] += o["total"]
        if d == today:
            count_today += 1
        if not o["fulfilled"]:
            to_ship += 1
    last7 = sum(v for d, v in by_day.items() if (today - d).days < 7)
    prev7 = sum(v for d, v in by_day.items() if 7 <= (today - d).days < 14)
    delta = f"{(last7 - prev7) / prev7 * 100:+.0f} %" if prev7 else None
    points = [[d.isoformat(), round(by_day[d], 2)] for d in sorted(by_day)]
    latest = [{"title": o["name"], "subtitle": _local_time(o["at"], tz), "value": _money(o["total"], cur),
               "status": "ok" if o["fulfilled"] else "warn"} for o in data["orders"][:4]]
    blocks = [
        {"type": "stats", "items": [
            {"type": "stat", "label": t("Revenue today"), "value": _money(by_day[today], cur), "icon": "banknote"},
            {"type": "stat", "label": t("Orders today"), "value": count_today, "icon": "shopping-bag"},
            {"type": "stat", "label": t("To ship"), "value": to_ship, "tone": "warn" if to_ship else None, "icon": "truck"},
            {"type": "stat", "label": t("Last 7 days"), "value": _money(last7, cur), "delta": delta,
             "hint": t("vs previous 7 days") if delta else None, "icon": "trending-up"}]},
        {"type": "chart", "kind": "bar", "series": [{"name": t("Revenue"), "points": points}], "unit": cur},
        {"type": "list", "items": latest, "empty": t("No order yet")},
    ]
    if data.get("truncated"):
        blocks.append({"type": "markdown", "text": t(
            "Only the latest {n} orders are counted: older days and the 7-day comparison are incomplete."
        ).format(n=len(data["orders"]))})
    return {"title": f"{t('Shopify')} · {data['shop']}", "link": "/settings/keys",
            "status": "warn" if to_ship > 10 or data.get("truncated") else "ok", "blocks": blocks}


def connect_card() -> dict:
    return {"title": t("Shopify"), "link": "/settings/keys", "blocks": [
        {"type": "list", "grid": True, "items": [{"icon": "shopping-bag", "title": t("Connect your store"),
                                                  "subtitle": "Shopify Admin API", "href": "/settings/keys"}]},
        {"type": "markdown", "text": _CONNECT.get(config.language(), _CONNECT["en"])},
    ]}


def card(force: bool = False) -> dict:
    store, token = credentials()
    if not (store and token):
        return connect_card()
    zone = config.load_config().get("timezone") or "UTC"
    key = (store, token[-6:], config.language(), zone)   # the card's texts and days follow language and zone
    asked = time.time()

    def cached() -> dict | None:
        with _lock:
            fresh = _cache["at"] >= asked if force else time.time() - _cache["at"] < _cache["ttl"]
            return _cache["card"] if _cache["key"] == key and fresh and _cache["card"] else None

    if (c := cached()) is not None:
        return c
    with _fetch_lock:
        if (c := cached()) is not None:                  # another request fetched it while this one waited
            return c
        return _load(store, token, zone, key)


def _load(store: str, token: str, zone: str, key: tuple) -> dict:
    try:
        tz = ZoneInfo(zone)
    except Exception:                                  # a zone this system does not know: UTC, like the other widgets
        tz = ZoneInfo("UTC")
    today = dt.datetime.now(tz).date()
    try:
        data = fetch(store, token, today - dt.timedelta(days=DAYS - 1))
    except RuntimeError as e:
        c, ttl = {"title": t("Shopify"), "link": "/settings/keys", "status": "error",
                  "blocks": [{"type": "markdown", "text": f"{store}: {e}"}]}, ERROR_CACHE_S
    else:
        c, ttl = build_card(data, today, tz), CACHE_S
    with _lock:
        _cache.update(at=time.time(), key=key, card=c, ttl=ttl)
    return c
