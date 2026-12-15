"""Token and cost statistics over the sessions (Settings -> Usage). See docs/dev/API.md#stats.

Every turn adds its usage to the session meta (`tokens`, `days`: sessions/store.add_usage). Sessions
created before those counters existed are backfilled once from their log (the raw Claude `result`
lines), then kept current by the runner. A running session is never backfilled (its last result
would be counted twice): it is counted from its log without saving, until it is idle.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time

from .sessions import journal, store

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None, "inflight": None}
_cache_full: dict = {"at": 0.0, "data": None, "inflight": None}    # every session (the export), same rules
CACHE_S = 20.0
FORCE_MIN_S = 3.0          # a forced refresh younger than this returns the cache
COMPUTE_WAIT_S = 120.0     # a call sharing a running computation waits at most this long
AGENT_DAYS = 30            # days of an agent's own history in the payload


def _scan_log(sid: str, days: dict | None = None) -> dict:
    """The token counters of a session from its log; `days` (optional) gets the tokens of each day too."""
    tk = store.empty_tokens()
    for ev in journal.read(sid, ("result",)):           # old raw lines and v2 events alike
        u = ev.get("usage")
        if isinstance(u, dict):
            for k, _ in store.TOKEN_KEYS:
                tk[k] += _int(u.get(k))
            if days is not None and _finite(ev.get("at")):
                try:
                    day = store.day_of(ev["at"])
                except (OverflowError, ValueError, OSError):    # a date out of range (damaged log): no day for it
                    continue
                days[day] = days.get(day, 0) + sum(_int(u.get(k)) for k, _ in store.TOKEN_KEYS)
    return tk


def _int(v) -> int:
    """A counter from a meta or a log; anything that is not a number (hand edit, other tool) counts as 0."""
    try:
        return int(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _float(v) -> float:
    try:
        f = float(v or 0)
    except (TypeError, ValueError, OverflowError):      # OverflowError: an integer too big for a float
        return 0.0
    return f if math.isfinite(f) else 0.0


def _text(v) -> str:
    """A string of a meta that JSON can carry: a lone surrogate (hand edit) would break the encoding of the answer."""
    return v.encode("utf-8", "replace").decode() if isinstance(v, str) else ""


def _tokens(sid: str, m: dict) -> dict:
    if isinstance(m.get("tokens"), dict) and (_int(m.get("tokens_v")) >= store.TOKENS_V or m.get("state") == "running"):
        return {k: _int(m["tokens"].get(k)) for k, _ in store.TOKEN_KEYS}
    if isinstance(m.get("tokens"), dict):              # counted before every result of a turn was: its log once
        return _recount(sid, m)
    turns = _int(m.get("turns"))
    tk = _scan_log(sid)
    if m.get("state") != "running":
        try:
            with store.edit(sid) as cur:
                # A turn that ran during the scan may be missing from `tk`: keep it unsaved, rescan next time.
                if (not isinstance(cur.get("tokens"), dict) and cur.get("state") != "running"
                        and _int(cur.get("turns")) == turns):
                    cur["tokens"], cur["tokens_v"] = tk, store.TOKENS_V
        except (KeyError, OSError):
            pass
    return tk


def _recount(sid: str, m: dict) -> dict:
    """The counters of a session from before TOKENS_V, taken again from its log (each key: the larger of the two,
    a log cut by the maintenance never lowers them). Saved with `tokens_v` unless a turn ran meanwhile."""
    old = {k: _int(m["tokens"].get(k)) for k, _ in store.TOKEN_KEYS}
    per_day: dict[str, int] = {}
    log = _scan_log(sid, per_day)
    tk = {k: max(old[k], log[k]) for k in old}
    turns = _int(m.get("turns"))
    try:
        with store.edit(sid) as cur:
            if cur.get("state") != "running" and _int(cur.get("turns")) == turns:
                cur["tokens"], cur["tokens_v"] = tk, store.TOKENS_V
                # each day kept only the last result of a steered turn too: the larger of the two, as above
                days = cur.get("days") if isinstance(cur.get("days"), dict) else {}
                for day, n in per_day.items():
                    d = days.get(day) if isinstance(days.get(day), dict) else None
                    if d is not None and n > _int(d.get("tokens")):
                        days[day] = {**d, "tokens": n}
                if days:
                    cur["days"] = m["days"] = days     # this payload reads them from `m`
    except Exception:  # noqa: BLE001 - a meta that cannot be written again (hand edit): counted again next time
        pass
    return tk


def _finite(v) -> bool:
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:                               # an integer too big for a float
        return False


def _when(v):
    """A date of a meta (Unix seconds or ISO text); anything else (NaN, a list...) would break the JSON answer."""
    return _text(v) if isinstance(v, str) else v if _finite(v) else None


def _project_of(path: str) -> str:
    parts = (path or "").split("/")
    return parts[1] if len(parts) >= 2 and parts[0] == "projects" else ""


def _where_label(path: str) -> dict:
    """{label, agent} of a "topics" row: "acme / blog", or "acme / blog / Writer" + agent "Writer" for an agent folder."""
    from . import agents
    p = agents.parse(path)
    if p:
        try:
            name = (agents.load(path)["name"] if agents.exists(path) else "") or p[2]
        except Exception:  # noqa: BLE001 - a broken agent.json never breaks the stats
            name = p[2]
        return {"label": f"{p[0]} / {p[1]} / {name}", "agent": name}
    rel = (path or "").removeprefix("projects/").replace("/topics/", " / ")
    return {"label": rel, "agent": None}


def _add(acc: dict, tk: dict, cost: float, turns: int) -> None:
    for k in tk:
        acc[k] = acc.get(k, 0) + tk[k]
    acc["total"] = acc.get("total", 0) + sum(tk.values())
    acc["cost_usd"] = round(acc.get("cost_usd", 0.0) + cost, 6)
    acc["turns"] = acc.get("turns", 0) + turns
    acc["sessions"] = acc.get("sessions", 0) + 1


def _by_engine(acc: dict, m: dict, total: int, cost: float, st: float = 1.0, sc: float = 1.0) -> None:
    """What each engine used (meta `engine_usage`, written per turn); what was used before it existed is the
    session's own engine (Claude Code for every session older than Engines)."""
    from . import engines
    eu = m.get("engine_usage") if isinstance(m.get("engine_usage"), dict) else {}
    parts = {str(k): (_int(v.get("tokens")), _float(v.get("cost"))) for k, v in eu.items() if isinstance(v, dict)}
    rest = (total - sum(t for t, _ in parts.values()), cost - sum(c for _, c in parts.values()))
    own = _text(m.get("engine")) or engines.DEFAULT
    if rest[0] > 0 or rest[1] > 1e-9:
        t, c = parts.get(own, (0, 0.0))
        parts[own] = (t + max(rest[0], 0), c + max(rest[1], 0.0))
    for eid, (t, c) in parts.items():
        t, c = round(t * st), c * sc                   # a period: this session's share of it
        row = acc.setdefault(eid, {"engine": eid, "label": engines.caps(eid)["label"] if engines.known(eid) else eid,
                                   "total": 0, "cost_usd": 0.0, "sessions": 0})
        row["total"] += t
        row["cost_usd"] = round(row["cost_usd"] + c, 6)
        row["sessions"] += 1


def _guess_via(m: dict) -> str:
    """Who paid the turns counted before `billing` existed (or not known): the key provider of the session's model
    (`openrouter/...`), else its engine's subscription, else "" (not known)."""
    from . import engines, providers
    via = engines.provider_of(_text(m.get("model")))
    if via and (providers.get(via) or {}).get("kind") == "key":
        return via
    eng = engines.thread_engine(m)
    sub = getattr(engines.module(eng), "SUBSCRIPTION", None) if engines.known(eng) else None
    return str(sub.get("id") or "") if isinstance(sub, dict) else ""


def _by_billing(acc: dict, m: dict, total: int, cost: float, guess: dict, st: float = 1.0, sc: float = 1.0) -> None:
    """What each payer used (meta `billing`, written per turn: providers.billing): a subscription (its value at the
    API price, paid by the plan) or a key provider (the real cost of its key). The rest: _guess_via."""
    bl = m.get("billing") if isinstance(m.get("billing"), dict) else {}
    parts = {str(k): (_int(v.get("tokens")), _float(v.get("cost"))) for k, v in bl.items() if isinstance(v, dict) and k}
    rest = (total - sum(t for t, _ in parts.values()), cost - sum(c for _, c in parts.values()))
    if rest[0] > 0 or rest[1] > 1e-9:
        key = (_text(m.get("model")), _text(m.get("csid_engine")))
        if key not in guess:
            guess[key] = _guess_via(m)
        t, c = parts.get(guess[key], (0, 0.0))
        parts[guess[key]] = (t + max(rest[0], 0), c + max(rest[1], 0.0))
    for via, (t, c) in parts.items():
        t, c = round(t * st), c * sc
        row = acc.setdefault(via, {"id": via, "total": 0, "cost_usd": 0.0, "sessions": 0})
        row["total"] += t
        row["cost_usd"] = round(row["cost_usd"] + c, 6)
        row["sessions"] += 1


def _billing_rows(acc: dict, past: bool = False) -> list[dict]:
    """The payers with their label, kind (subscription | key | ""), plan (a key provider paid by a monthly plan:
    OpenCode Go, Z.AI Coding Plan... not a real API cost) and, for a key, the name of the vault entry selected now
    (none for a period over before today: the key used then is not kept)."""
    from . import config, providers
    cfg = config.load_config()
    out = []
    for via, row in acc.items():
        p = providers.get(via) if via else None
        kind = p["kind"] if p else ""
        out.append({**row, "label": (p or {}).get("label") or via or "?", "kind": kind, "plan": bool((p or {}).get("plan")),
                    "key": providers.chosen_key(cfg, via) if kind == "key" and not past else ""})
    return sorted(out, key=lambda x: (x["cost_usd"], x["total"]), reverse=True)


def _median(values: list[float]) -> float | None:
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    return round(v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2, 3)


def _in_period(m: dict, since: str, until: str) -> tuple[int, float]:
    """(tokens, cost) of a session over the days since..until (YYYY-MM-DD, both included; its meta `days`)."""
    tok, cost = 0, 0.0
    for day, d in (m.get("days") if isinstance(m.get("days"), dict) else {}).items():
        if isinstance(d, dict) and isinstance(day, str) and _DAY.fullmatch(day) and since <= day <= until:
            tok += _int(d.get("tokens"))
            cost += _float(d.get("cost"))
    return tok, cost


def _share(tk: dict, tok: int) -> dict:
    """The counters of a session scaled to `tok` tokens (a period): each kind in the session's own proportions,
    the rounding left on the largest one so that they add up to `tok` exactly."""
    total = sum(tk.values())
    if not total:
        return {**tk, "input": tok} if tok else dict(tk)
    out = {k: round(v * tok / total) for k, v in tk.items()}
    big = max(out, key=lambda k: tk[k])
    out[big] += tok - sum(out.values())
    return out


def compute(full: bool = False, since: str | None = None, until: str | None = None) -> dict:
    """The usage payload. `full` (the export) keeps every session instead of the top 100. `since` / `until`
    (YYYY-MM-DD, Harness time zone, both included): only what was used on those days - tokens and cost exactly
    (the meta `days`), the rest (input / output / cache, turns, engines, payers) in each session's own proportions
    (the meta keeps them for the whole session only). `days` (the chart) is never cut."""
    period = bool(since and until)
    totals: dict = {}
    projects: dict[str, dict] = {}
    topics: dict[str, dict] = {}
    days: dict[str, dict] = {}
    path_days: dict[str, dict[str, dict]] = {}      # per folder, for the agents: {path: {day: {tokens, cost_usd}}}
    sessions = []
    by_engine: dict[str, dict] = {}
    by_billing: dict[str, dict] = {}
    guess: dict = {}
    starts: list[float] = []
    firsts: list[float] = []
    for sid in store.list_ids():
        m = store.read_cached(sid)          # shared, never mutated here: unchanged metas are not parsed again
        if m is None:
            continue
        tk = _tokens(sid, m)
        cost = _float(m.get("cost_usd"))
        turns = _int(m.get("turns"))
        all_tok, all_cost, st, sc = sum(tk.values()), cost, 1.0, 1.0
        if period:
            p_tok, p_cost = _in_period(m, since, until)   # type: ignore[arg-type]
            st = min(1.0, p_tok / all_tok) if all_tok else 0.0
            sc = min(1.0, p_cost / all_cost) if all_cost > 0 else 0.0
        latency = m.get("latency")
        for pair in latency if isinstance(latency, list) else []:
            if isinstance(pair, list) and pair and _finite(pair[0]):
                starts.append(float(pair[0]))
                if len(pair) > 1 and _finite(pair[1]):
                    firsts.append(float(pair[1]))
        path = _text(m.get("path"))
        for day, d in (m.get("days") if isinstance(m.get("days"), dict) else {}).items():
            if isinstance(d, dict) and isinstance(day, str) and _DAY.fullmatch(day):   # a hand-made key sorted
                cur = days.setdefault(day, {"date": day, "tokens": 0, "cost_usd": 0.0})    # after them pushed real days out
                for cur in (cur, path_days.setdefault(path, {}).setdefault(day, {"date": day, "tokens": 0, "cost_usd": 0.0})):
                    cur["tokens"] += _int(d.get("tokens"))
                    cur["cost_usd"] = round(cur["cost_usd"] + _float(d.get("cost")), 6)
        if period:
            if not p_tok and p_cost <= 0:              # nothing used in the period: not a row of it
                continue
            tk = _share(tk, min(p_tok, all_tok) if all_tok else p_tok)
            cost = min(p_cost, all_cost) if all_cost > 0 else p_cost
            turns = max(1, round(turns * st)) if turns and p_tok else 0
        _add(totals, tk, cost, turns)
        _add(projects.setdefault(_project_of(path), {"name": _project_of(path)}), tk, cost, turns)
        _add(topics.setdefault(path, {"path": path}), tk, cost, turns)
        _by_engine(by_engine, m, all_tok, all_cost, st, sc)
        _by_billing(by_billing, m, all_tok, all_cost, guess, st, sc)
        title = _text(m.get("title"))
        sessions.append({"id": sid, "title": title or "Untitled", "path": path,
                         "archived": bool(m.get("archived")), "updated": _when(m.get("updated")) or _when(m.get("created")),
                         **tk, "total": sum(tk.values()), "cost_usd": round(cost, 6), "turns": turns})
    for row in topics.values():
        row.update(_where_label(row["path"]))
    # one row per agent folder: what `topics` counts for it, with its own days (the agent page draws them)
    agents = [{**row, "name": row["agent"], "days": [d for _, d in sorted(path_days.get(row["path"], {}).items())][-AGENT_DAYS:]}
              for row in topics.values() if row.get("agent")]
    by_total = lambda x: (x.get("total", 0), x.get("cost_usd", 0))  # noqa: E731
    sessions.sort(key=by_total, reverse=True)
    # the chart: the last DAYS_KEPT days, and every day of the period (an old one a quiet session still has)
    recent = set(sorted(days)[-store.DAYS_KEPT:])
    return {
        "totals": totals or {**store.empty_tokens(), "total": 0, "cost_usd": 0.0, "turns": 0, "sessions": 0},
        "projects": sorted(projects.values(), key=by_total, reverse=True),
        "topics": sorted(topics.values(), key=by_total, reverse=True),
        "agents": sorted(agents, key=by_total, reverse=True),
        "sessions": sessions if full else sessions[:100],
        "engines": sorted(by_engine.values(), key=lambda x: (x["total"], x["cost_usd"]), reverse=True),
        # who paid: the subscriptions (value at the API price) and the API keys (their real cost)
        "billing": _billing_rows(by_billing, bool(period and until < store.day_of(time.time()))),  # type: ignore[operator]
        "days": [days[k] for k in sorted(days) if k in recent or (period and since <= k <= until)],  # type: ignore[operator]
        # recent turns of every session: seconds until Claude Code's first event / its first answer
        "latency": {"start_s": _median(starts), "first_answer_s": _median(firsts), "turns": len(starts)},
        "today": store.day_of(time.time()),            # the Harness time zone: the presets of the period count from it
        "period": {"from": since, "to": until} if period else None,
        "at": time.time(),
    }


_cache_periods: dict[tuple, dict] = {}     # (full, since, until) -> a cache like the two above
PERIODS_KEPT = 8


def _cache_of(full: bool, since: str | None, until: str | None) -> dict:
    if not (since and until):
        return _cache_full if full else _cache
    key = (full, since, until)
    with _lock:
        c = _cache_periods.get(key)
        if c is None:
            if len(_cache_periods) >= PERIODS_KEPT:     # the oldest one asked goes
                _cache_periods.pop(next(iter(_cache_periods)))
            c = _cache_periods[key] = {"at": 0.0, "data": None, "inflight": None}
        return c


def period(since: str | None, until: str | None) -> tuple[str | None, str | None]:
    """The `from` / `to` of a request: both real dates (YYYY-MM-DD) with from <= to, or neither. ValueError else."""
    from datetime import date
    if not since and not until:
        return None, None
    try:
        a, b = date.fromisoformat(str(since)), date.fromisoformat(str(until))
    except (TypeError, ValueError):
        raise ValueError("from and to are two dates YYYY-MM-DD") from None
    if not (_DAY.fullmatch(str(since)) and _DAY.fullmatch(str(until))) or a > b:
        raise ValueError("from and to are two dates YYYY-MM-DD, from <= to")
    return a.isoformat(), b.isoformat()


def invalidate() -> None:
    with _lock:
        for c in (_cache, _cache_full, *_cache_periods.values()):
            c["at"], c["data"] = 0.0, None


def tokens(force: bool = False, full: bool = False, since: str | None = None, until: str | None = None) -> dict:
    """The usage payload, cached CACHE_S seconds. `force` (the Refresh button) recomputes unless the cache is
    under FORCE_MIN_S old. The computation runs outside `_lock`: readers of a cached payload never wait for it,
    and calls that arrive while it runs share its result instead of starting another one. `full`: every session
    (the export), cached apart with the same rules; so is each period (`since` / `until`, see compute)."""
    cache = _cache_of(full, since, until)
    with _lock:
        age = time.time() - cache["at"]
        if cache["data"] is not None and age < (FORCE_MIN_S if force else CACHE_S):
            return cache["data"]
        inflight = cache.get("inflight")
        mine = inflight is None
        if mine:
            inflight = cache["inflight"] = threading.Event()
        elif cache["data"] is not None and not force:
            return cache["data"]                       # stale, a recompute is already on its way
    if not mine:
        inflight.wait(COMPUTE_WAIT_S)
        with _lock:
            if cache["data"] is not None:
                return cache["data"]
    try:
        data = (compute(full=full, since=since, until=until) if since and until
                else compute(full=True) if full else compute())
        with _lock:
            cache["data"], cache["at"] = data, time.time()
    finally:
        if mine:
            with _lock:
                cache["inflight"] = None
            inflight.set()
    return data


# ---------------------------------------------------------------- export (Settings -> Usage, `maxxing usage export`)
EXPORT_GROUPS = ("days", "projects", "topics", "agents", "sessions")
_COUNTS = ("total", "input", "output", "cache_read", "cache_write", "cost_usd", "turns")
_COLUMNS = {
    "days": ("date", "tokens", "cost_usd"),
    "projects": ("project", *_COUNTS, "sessions"),
    "topics": ("path", "label", "agent", *_COUNTS, "sessions"),
    "agents": ("path", "agent", "label", *_COUNTS, "sessions"),
    "sessions": ("id", "title", "path", "archived", "updated", *_COUNTS),
}


def export_rows(group: str, since: str | None = None, until: str | None = None) -> tuple[tuple[str, ...], list[dict]]:
    """(columns, rows) of one grouping of the usage, every session included (of the period `since` / `until` when
    given; the days: only those of the period). Raises ValueError on an unknown group."""
    if group not in EXPORT_GROUPS:
        raise ValueError(group)
    data = tokens(full=True, since=since, until=until)        # concurrent exports share one computation, cached CACHE_S seconds
    cols = _COLUMNS[group]
    rows = []
    for r in data[group]:
        if group == "days" and since and until and not (since <= r["date"] <= until):
            continue
        r = {**r, "project": r.get("name") or "", "agent": r.get("agent") or r.get("name") or ""} if group != "sessions" else r
        rows.append({c: r.get(c, "") if r.get(c) is not None else "" for c in cols})
    return cols, rows


def _cell(v) -> str:
    """A CSV cell that a spreadsheet never runs as a formula: a title or a folder name starting with = + - @ (or a
    tab / carriage return) gets a leading apostrophe. Numbers are written as they are."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(round(v, 6)) if isinstance(v, float) else str(v)
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def export_csv(group: str, since: str | None = None, until: str | None = None) -> str:
    import csv
    import io
    cols, rows = export_rows(group, since, until)
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow([_cell(r[c]) for c in cols])
    return out.getvalue()
