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


def _by_engine(acc: dict, m: dict, total: int, cost: float) -> None:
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


def _by_billing(acc: dict, m: dict, total: int, cost: float, guess: dict) -> None:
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
        row = acc.setdefault(via, {"id": via, "total": 0, "cost_usd": 0.0, "sessions": 0})
        row["total"] += t
        row["cost_usd"] = round(row["cost_usd"] + c, 6)
        row["sessions"] += 1


def _billing_rows(acc: dict) -> list[dict]:
    """The payers with their label, kind (subscription | key | "") and, for a key, the name of the vault entry used."""
    from . import config, providers
    cfg = config.load_config()
    out = []
    for via, row in acc.items():
        p = providers.get(via) if via else None
        kind = p["kind"] if p else ""
        out.append({**row, "label": (p or {}).get("label") or via or "?", "kind": kind,
                    "key": providers.chosen_key(cfg, via) if kind == "key" else ""})
    return sorted(out, key=lambda x: (x["cost_usd"], x["total"]), reverse=True)


def _median(values: list[float]) -> float | None:
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    return round(v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2, 3)


def compute(full: bool = False) -> dict:
    """The usage payload. `full` (the export) keeps every session instead of the top 100."""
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
        latency = m.get("latency")
        for pair in latency if isinstance(latency, list) else []:
            if isinstance(pair, list) and pair and _finite(pair[0]):
                starts.append(float(pair[0]))
                if len(pair) > 1 and _finite(pair[1]):
                    firsts.append(float(pair[1]))
        path = _text(m.get("path"))
        _add(totals, tk, cost, turns)
        _add(projects.setdefault(_project_of(path), {"name": _project_of(path)}), tk, cost, turns)
        _add(topics.setdefault(path, {"path": path}), tk, cost, turns)
        for day, d in (m.get("days") if isinstance(m.get("days"), dict) else {}).items():
            if isinstance(d, dict) and isinstance(day, str) and _DAY.fullmatch(day):   # a hand-made key sorted
                cur = days.setdefault(day, {"date": day, "tokens": 0, "cost_usd": 0.0})    # after them pushed real days out
                for cur in (cur, path_days.setdefault(path, {}).setdefault(day, {"date": day, "tokens": 0, "cost_usd": 0.0})):
                    cur["tokens"] += _int(d.get("tokens"))
                    cur["cost_usd"] = round(cur["cost_usd"] + _float(d.get("cost")), 6)
        _by_engine(by_engine, m, sum(tk.values()), cost)
        _by_billing(by_billing, m, sum(tk.values()), cost, guess)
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
    return {
        "totals": totals or {**store.empty_tokens(), "total": 0, "cost_usd": 0.0, "turns": 0, "sessions": 0},
        "projects": sorted(projects.values(), key=by_total, reverse=True),
        "topics": sorted(topics.values(), key=by_total, reverse=True),
        "agents": sorted(agents, key=by_total, reverse=True),
        "sessions": sessions if full else sessions[:100],
        "engines": sorted(by_engine.values(), key=lambda x: (x["total"], x["cost_usd"]), reverse=True),
        # who paid: the subscriptions (value at the API price) and the API keys (their real cost)
        "billing": _billing_rows(by_billing),
        "days": [days[k] for k in sorted(days)][-store.DAYS_KEPT:],
        # recent turns of every session: seconds until Claude Code's first event / its first answer
        "latency": {"start_s": _median(starts), "first_answer_s": _median(firsts), "turns": len(starts)},
        "at": time.time(),
    }


def invalidate() -> None:
    with _lock:
        for c in (_cache, _cache_full):
            c["at"], c["data"] = 0.0, None
        _day_cache.clear()


def tokens(force: bool = False, full: bool = False) -> dict:
    """The usage payload, cached CACHE_S seconds. `force` (the Refresh button) recomputes unless the cache is
    under FORCE_MIN_S old. The computation runs outside `_lock`: readers of a cached payload never wait for it,
    and calls that arrive while it runs share its result instead of starting another one. `full`: every session
    (the export), cached apart with the same rules."""
    cache = _cache_full if full else _cache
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
        data = compute(full=True) if full else compute()
        with _lock:
            cache["data"], cache["at"] = data, time.time()
    finally:
        if mine:
            with _lock:
                cache["inflight"] = None
            inflight.set()
    return data


# ---------------------------------------------------------------- one day (Settings -> Usage, a bar of "Tokens per day")
_day_cache: dict[str, tuple[float, dict]] = {}
DAY_CACHE_KEEP = 8          # days kept in the cache (a user clicking from bar to bar)


def day(date: str) -> dict:
    """Who used the tokens of one day (`YYYY-MM-DD`, Harness time zone): the projects, topics, agents and sessions
    with that day in their meta `days` ({tokens, cost}: the only counters kept per day, no input/output split).
    Every session (archived ones too), sorted by tokens; cached CACHE_S seconds per day like `tokens()`."""
    if not _DAY.fullmatch(date or ""):
        raise ValueError("date must be YYYY-MM-DD")
    with _lock:
        hit = _day_cache.get(date)
        if hit and time.time() - hit[0] < CACHE_S:
            return hit[1]
    data = _compute_day(date)
    with _lock:
        _day_cache[date] = (time.time(), data)
        for old in sorted(_day_cache, key=lambda k: _day_cache[k][0])[:-DAY_CACHE_KEEP]:
            del _day_cache[old]
    return data


def _day_add(acc: dict, tokens: int, cost: float) -> None:
    acc["total"] = acc.get("total", 0) + tokens
    acc["cost_usd"] = round(acc.get("cost_usd", 0.0) + cost, 6)
    acc["sessions"] = acc.get("sessions", 0) + 1


def _compute_day(date: str) -> dict:
    totals: dict = {"total": 0, "cost_usd": 0.0, "sessions": 0}
    projects: dict[str, dict] = {}
    topics: dict[str, dict] = {}
    sessions = []
    for sid in store.list_ids():
        m = store.read_cached(sid)
        days = m.get("days") if isinstance(m, dict) and isinstance(m.get("days"), dict) else {}
        d = days.get(date)
        if not isinstance(d, dict):
            continue
        tokens, cost = _int(d.get("tokens")), _float(d.get("cost"))
        if tokens <= 0 and cost <= 0:
            continue
        path = _text(m.get("path"))
        _day_add(totals, tokens, cost)
        _day_add(projects.setdefault(_project_of(path), {"name": _project_of(path)}), tokens, cost)
        _day_add(topics.setdefault(path, {"path": path}), tokens, cost)
        sessions.append({"id": sid, "title": _text(m.get("title")) or "Untitled", "path": path,
                         "archived": bool(m.get("archived")), "total": tokens, "cost_usd": round(cost, 6)})
    for row in topics.values():
        row.update(_where_label(row["path"]))
    agents = [{**row, "name": row["agent"]} for row in topics.values() if row.get("agent")]
    by_total = lambda x: (x.get("total", 0), x.get("cost_usd", 0))  # noqa: E731
    sessions.sort(key=by_total, reverse=True)
    return {
        "date": date,
        "totals": totals,
        "projects": sorted(projects.values(), key=by_total, reverse=True),
        "topics": sorted(topics.values(), key=by_total, reverse=True),
        "agents": sorted(agents, key=by_total, reverse=True),
        "sessions": sessions[:100],
        "at": time.time(),
    }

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


def export_rows(group: str) -> tuple[tuple[str, ...], list[dict]]:
    """(columns, rows) of one grouping of the usage, every session included. Raises ValueError on an unknown group."""
    if group not in EXPORT_GROUPS:
        raise ValueError(group)
    data = tokens(full=True)        # concurrent exports share one computation, cached CACHE_S seconds
    cols = _COLUMNS[group]
    rows = []
    for r in data[group]:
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


def export_csv(group: str) -> str:
    import csv
    import io
    cols, rows = export_rows(group)
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow([_cell(r[c]) for c in cols])
    return out.getvalue()
