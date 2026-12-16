"""How an agent's runs went over a period: counts, failures, time, cost (`maxxing agents stats`,
GET /api/agents/{project}/{topic}/{name}/stats and GET /api/agents/stats).

Computed when asked from what the agent's thread already holds (agents.thread: a `result` per ended run with `ok`,
`cost`, `duration_ms` and its tools, a `skip` per trigger refused): nothing more is recorded. The thread keeps the
last ~500 messages of the automations, so a busy agent over a long period is cut: `truncated` says so.
A run that failed is `budget` (the agent's or the job's cap stopped it), `limit` (the plan's usage limit) or `failed`.
Tool errors are those of the tools the thread keeps for a run (the last 40; the run's session has them all).
"""
from __future__ import annotations

import math
import statistics
import time

DAY_S = 86400
DAYS_MAX = 365


def _kind(text: str) -> str:
    from . import crons
    from .sessions import runner
    if text.startswith((runner.BUDGET_ERROR, runner.CRON_BUDGET_ERROR.partition("{")[0])):
        return "budget"
    return "limit" if crons.classify_failure(text) == "limit" else "failed"


def _failure(m: dict) -> str:
    """Why a run that did not work stopped: budget, limit (usage limit of the plan) or failed. The result's text is
    the turn's last words (the error only when it said nothing): when they tell nothing, the error of its session does."""
    why = _kind(str(m.get("text") or ""))
    if why == "failed" and m.get("session"):
        try:
            from .sessions import store
            why = _kind(str((store.read(str(m["session"])) or {}).get("error") or ""))
        except Exception:  # noqa: BLE001 - a session gone: the text said what there is
            pass
    return why


def _p90(values: list[float]) -> float | None:
    if not values:
        return None
    return sorted(values)[max(0, math.ceil(0.9 * len(values)) - 1)]


def _round(v: float | None, n: int = 4) -> float | None:
    return None if v is None else round(v, n)


def _window(msgs: list[dict], start: float, end: float) -> dict:
    # runs of the automations only: the owner's conversation (its sessions) and a group's turns are not runs
    chat = {m.get("session") for m in msgs if m.get("kind") == "run" and m.get("owner") and m.get("session")}
    results = [m for m in msgs if m.get("kind") == "result" and start <= (m.get("at") or 0) < end
               and not m.get("group") and m.get("session") not in chat]
    skips = [m for m in msgs if m.get("kind") == "skip" and start <= (m.get("at") or 0) < end]
    ok = failed = budget = limit = 0
    for m in results:
        if m.get("ok") is not False:
            ok += 1
            continue
        why = _failure(m)
        budget += why == "budget"
        limit += why == "limit"
        failed += why == "failed"
    costs = [float(m["cost"]) for m in results if isinstance(m.get("cost"), (int, float)) and m["cost"] >= 0]
    secs = [m["duration_ms"] / 1000 for m in results
            if isinstance(m.get("duration_ms"), (int, float)) and m["duration_ms"] > 0]
    errors = sum(1 for m in results for t in m.get("tools") or [] if isinstance(t, dict) and t.get("error"))
    n = len(results)
    reasons: dict[str, int] = {}
    for m in skips:
        reasons[str(m.get("reason") or "")] = reasons.get(str(m.get("reason") or ""), 0) + 1
    return {"runs": n, "ok": ok, "failed": failed, "budget_stopped": budget, "limit_stopped": limit,
            "failure_rate": _round((n - ok) / n, 3) if n else None,
            "skipped": dict(sorted(reasons.items())),
            "duration_s": {"median": _round(statistics.median(secs), 1) if secs else None, "p90": _round(_p90(secs), 1)},
            "cost_usd": {"total": round(sum(costs), 4), "mean": _round(sum(costs) / len(costs)) if costs else None,
                         "median": _round(statistics.median(costs)) if costs else None,
                         "per_ok_run": _round(sum(costs) / ok) if ok and costs else None},
            "tool_errors_per_run": _round(errors / n, 2) if n else None}


def _delta(now: float | None, before: float | None) -> float | None:
    """Relative change against the previous period (0.25 = 25 % more); None when either is missing or before is 0."""
    return None if now is None or not before else round((now - before) / before, 3)


def agent_stats(path: str, days: int = 7, now: float | None = None) -> dict:
    """{path, days, since, runs, ..., previous: the same for the days before, change: {runs, failure_rate, duration_median,
    cost_mean}, truncated}. `change` is relative to the previous period."""
    from . import agents
    days = max(1, min(int(days), DAYS_MAX))
    now = time.time() if now is None else now
    start = now - days * DAY_S
    msgs = agents._thread_all(path)
    cur, prev = _window(msgs, start, now + 1), _window(msgs, start - days * DAY_S, start)
    first = min((m.get("at") or now for m in msgs), default=now)
    return {"path": path, "days": days, "since": start, **cur, "previous": prev,
            "change": {"runs": _delta(cur["runs"], prev["runs"]), "failure_rate": _delta(cur["failure_rate"], prev["failure_rate"]),
                       "duration_median": _delta(cur["duration_s"]["median"], prev["duration_s"]["median"]),
                       "cost_mean": _delta(cur["cost_usd"]["mean"], prev["cost_usd"]["mean"])},
            "truncated": bool(msgs) and first > start - days * DAY_S and len(msgs) >= agents.THREAD_KEEP}


def all_stats(days: int = 7) -> list[dict]:
    from . import agents
    return [agent_stats(a["path"], days) for a in agents.list_agents(counts=False)]
