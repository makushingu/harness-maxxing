"""Settings -> Usage, a period: GET /api/stats/tokens?from=&to= (and the export)."""
from __future__ import annotations

from maxxing import stats
from maxxing.sessions import store


def _session(path: str, title: str, days: dict, tokens: dict, cost: float, turns: int, **extra) -> str:
    m = store.new_meta(path, title)
    m.update(days=days, tokens=tokens, tokens_v=store.TOKENS_V, cost_usd=cost, turns=turns, **extra)
    store.create(m)
    return m["id"]


def _seed():
    a = _session("projects/acme/topics/blog", "A",
                 {"2026-12-01": {"tokens": 300, "cost": 0.3}, "2026-12-05": {"tokens": 100, "cost": 0.1}},
                 {"input": 40, "output": 40, "cache_read": 300, "cache_write": 20}, 0.4, 4,
                 billing={"claude-sub": {"tokens": 400, "cost": 0.4}})
    b = _session("projects/shop/topics/web", "B", {"2026-11-20": {"tokens": 1000, "cost": 2.0}},
                 {"input": 500, "output": 500, "cache_read": 0, "cache_write": 0}, 2.0, 2)
    return a, b


def test_a_period_counts_only_its_days(client, mx):
    a, b = _seed()
    r = client.get("/api/stats/tokens?from=2026-12-05&to=2026-12-09").json()
    assert r["period"] == {"from": "2026-12-05", "to": "2026-12-09"} and r["today"]
    assert r["totals"]["total"] == 100 and abs(r["totals"]["cost_usd"] - 0.1) < 1e-9
    assert r["totals"]["sessions"] == 1 and r["totals"]["turns"] == 1               # 4 turns x 1/4 of the tokens
    assert r["totals"]["cache_read"] == 75 and r["totals"]["input"] == 10            # the session's own proportions
    assert [s["id"] for s in r["sessions"]] == [a] and [p["name"] for p in r["projects"]] == ["acme"]
    assert r["billing"][0]["total"] == 100 and abs(r["billing"][0]["cost_usd"] - 0.1) < 1e-9
    assert sum(e["total"] for e in r["engines"]) == 100
    assert [d["date"] for d in r["days"]] == ["2026-11-20", "2026-12-01", "2026-12-05"]   # the chart: every day
    one = client.get("/api/stats/tokens?from=2026-11-20&to=2026-11-20").json()
    assert one["totals"]["total"] == 1000 and [s["id"] for s in one["sessions"]] == [b]
    every = client.get("/api/stats/tokens").json()
    assert every["period"] is None and every["totals"]["total"] == 1400 and every["totals"]["sessions"] == 2
    empty = client.get("/api/stats/tokens?from=2025-01-01&to=2025-01-31").json()
    assert empty["totals"]["total"] == 0 and empty["sessions"] == []


def test_a_bad_period_is_refused(client, mx):
    for q in ("from=2026-12-05", "from=2026-12-09&to=2026-12-01", "from=2026-13-01&to=2026-13-02", "from=x&to=y",
              "from=20261201&to=20261202"):
        r = client.get(f"/api/stats/tokens?{q}")
        assert r.status_code == 400 and "bad_period" in r.text, q


def test_the_export_of_a_period(client, mx):
    _seed()
    csv = client.get("/api/stats/export?group=days&format=csv&from=2026-12-01&to=2026-12-31").text.splitlines()
    assert csv == ["date,tokens,cost_usd", "2026-12-01,300,0.3", "2026-12-05,100,0.1"]
    rows = client.get("/api/stats/export?group=sessions&format=json&from=2026-11-01&to=2026-11-30").json()["rows"]
    assert [r["title"] for r in rows] == ["B"]
    assert client.get("/api/stats/export?group=days&from=2026-12-05").status_code == 400


def test_each_period_is_cached_apart(client, mx):
    _seed()
    one = stats.tokens(since="2026-12-01", until="2026-12-01")
    assert stats.tokens(since="2026-12-01", until="2026-12-01") is one and stats.tokens() is not one
    for i in range(stats.PERIODS_KEPT + 2):
        stats.tokens(since=f"2026-10-{i + 1:02d}", until="2026-10-31")
    assert len(stats._cache_periods) == stats.PERIODS_KEPT
    stats.invalidate()
    assert stats.tokens(since="2026-12-01", until="2026-12-01") is not one


def test_an_old_period_keeps_its_days_in_the_chart_and_the_export(client, mx, monkeypatch):
    monkeypatch.setattr(store, "DAYS_KEPT", 2)
    _seed()
    _session("projects/acme/topics/news", "C", {"2026-12-10": {"tokens": 5, "cost": 0.0}},
             {"input": 5, "output": 0, "cache_read": 0, "cache_write": 0}, 0.0, 1)
    r = client.get("/api/stats/tokens?from=2026-11-20&to=2026-11-20").json()
    assert r["totals"]["total"] == 1000 and "2026-11-20" in [d["date"] for d in r["days"]]
    csv = client.get("/api/stats/export?group=days&format=csv&from=2026-11-20&to=2026-11-20").text.splitlines()
    assert csv == ["date,tokens,cost_usd", "2026-11-20,1000,2.0"]



def test_a_past_period_names_no_key(client, mx):
    import time

    from maxxing import config
    config.update_config(providers={"openrouter": {"key": "OR_NEW"}})
    today = store.day_of(time.time())
    _session("projects/acme/topics/blog", "A", {"2026-11-20": {"tokens": 10, "cost": 0.1}, today: {"tokens": 10, "cost": 0.1}},
             {"input": 20, "output": 0, "cache_read": 0, "cache_write": 0}, 0.2, 2, billing={"openrouter": {"tokens": 20, "cost": 0.2}})
    past = client.get("/api/stats/tokens?from=2026-11-20&to=2026-11-20").json()["billing"]
    assert past[0]["key"] == ""                                  # the key used then is not known: never today's name
    now = client.get(f"/api/stats/tokens?from={today}&to={today}").json()["billing"]
    assert now[0]["key"] == "OR_NEW"


def test_a_monthly_plan_is_not_counted_as_api_cost(client, mx):
    _session("projects/acme/topics/blog", "A", {"2026-12-01": {"tokens": 20, "cost": 0.2}},
             {"input": 20, "output": 0, "cache_read": 0, "cache_write": 0}, 0.2, 2,
             billing={"openrouter": {"tokens": 10, "cost": 0.1}, "opencode-go": {"tokens": 10, "cost": 0.1}})
    rows = {b["id"]: b for b in client.get("/api/stats/tokens?force=1").json()["billing"]}
    assert rows["opencode-go"]["plan"] is True and rows["openrouter"]["plan"] is False
