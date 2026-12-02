"""What an agent's turn cost when Claude never reported it.

Claude Code reports a turn's cost in its final `result` line. A turn stopped before it (its timeout, a stop, a
crash) has none: the runner records 0, so the agent's daily budget (`day_cost`, `--max-budget-usd`) never saw
those tokens. Measured on this product's own agents: an hourly agent that waited for its background jobs
(`sleep 598`, polling loops) until its 55 min timeout spent ~125 $ of tokens in 34 such turns, all counted 0 $,
and its 100 $ budget never stopped it.

`charge_unbilled(sid)` reads the calls to the model of the ended turn in the journal (sub-agents included, each
message once), prices their usage (`PRICES`, list prices per million tokens) and adds it to the session meta like a
`result` would (cost_usd, tokens, days): the budget, the agent page and Stats then count it. `estimated_usd` in
the meta keeps what was estimated. Done once per turn (the `mx_done` line is remembered). Claude Code still saves
the cost of a turn stopped by SIGTERM in its thread: the next `--resume` reports it in its total, so the estimate
is kept in `thread_cost.estimated` and taken off that next turn (store.turn_cost).

Output tokens: the `output` of a `usage` event can be a PARTIAL snapshot taken while the call was still being written
(Claude Code: 412 tokens where its `result` says 6 953), so a turn that never reached its `result` would be charged a
fraction of its real output. Each call's output is therefore also ESTIMATED from what the call wrote (the text,
reasoning and tool calls that follow its `usage` event in the journal) by its engine (`Engine.estimate_output`),
and the larger is kept.
"""
from __future__ import annotations

import json
import logging
import time

from .sessions import journal

log = logging.getLogger("maxxing.agent_cost")

USAGE_KEYS = ("input", "output", "cache_read", "cache_write")      # the contract's (engines/contract.py)


def cost_of(usage: dict, model: str, engine: str = "") -> float:
    """The price of one call's tokens that its engine never reported, by that engine's driver (its own price list:
    `Engine.estimate_cost`; 0 when it has none). `engine` "" = the default engine (a journal from before engines)."""
    from . import engines
    return float(engines.driver(engine or engines.DEFAULT).estimate_cost(model, usage) or 0.0)


def _written(ev: dict) -> int:
    """Characters of an event of the model's own output (a text, a thought, the name and input of a tool call)."""
    t = ev.get("type")
    if t in ("assistant", "thinking"):
        return len(str(ev.get("text") or ""))
    if t == "tool_use":
        return len(str(ev.get("name") or "")) + len(json.dumps(ev.get("input") or {}, ensure_ascii=False))
    return 0


def last_turn(lines, at: float | None = None, engine: str = "") -> tuple[dict | None, dict, float]:
    """The ended turn of a journal (its lines after the last `mx_user`, or after the one sent at `at` - meta
    last_turn.at - when a message queued meanwhile already started) -> (its `mx_done` line, None unless the turn
    ended without a `result` - its timeout, a crash - and was not stopped by the owner; its usage {input, output,
    cache_read, cache_write} summed over every call to the model; its estimated cost). Old (raw) and current
    journals alike: `journal.events` gives one `usage` event per call, sub-agents included (an old journal only: the
    runner stores none)."""
    from . import engines
    calls: list[list] = []                              # [usage event, model, characters written by the call]
    now: dict[bool, list | None] = {False: None, True: None}    # the call being written: the model's, a sub-agent's
    done, result, mine = None, False, False
    for ev in journal.events(lines, ("mx_user", "mx_done", "usage", "result", "assistant", "thinking", "tool_use"),
                             sub=True):
        t = ev.get("type")
        if t == "mx_user":
            if ev.get("injected") is True:
                continue                                # added to the running turn (Add to plan): the same turn goes on
            if mine:
                break                                   # the next message's turn: the one at `at` is over
            calls, done, result = [], None, False
            now = {False: None, True: None}
            v = ev.get("at") if at else None
            mine = bool(at) and abs((float(v) if isinstance(v, (int, float)) else 0.0) - float(at)) < 1e-3
        elif t == "result":
            result = True
        elif t == "mx_done":
            done = ev
        elif t == "usage":
            now[bool(ev.get("sub"))] = [ev, str(ev.get("model") or ""), 0]
            calls.append(now[bool(ev.get("sub"))])
        elif now[bool(ev.get("sub"))] is not None:      # what follows a `usage` event up to the next is that call's
            now[bool(ev.get("sub"))][2] += _written(ev)
    if done is None or result or done.get("stopped"):
        return None, {}, 0.0                            # a stop or a steer by the owner: not a lost turn
    drv = engines.driver(engine or engines.DEFAULT)
    calls = [({**u, "output": drv.estimate_output(chars, int(u.get("output") or 0))}, model) for u, model, chars in calls]
    usage = {k: sum(int(u.get(k) or 0) for u, _ in calls) for k in USAGE_KEYS}
    return done, usage, round(sum((cost_of(u, model, engine) for u, model in calls), 0.0), 6)


def charge_unbilled(sid: str, at: float | None = None) -> float:
    """Adds the estimated cost of the session's ended turn (the one sent at `at` when given) when its engine never
    reported it -> the $ added (0: nothing to add, already added, or the turn reported its cost)."""
    from . import engines
    from .sessions import store
    eng = engines.thread_engine(store.read(sid) or {})   # the engine whose turn was lost: its prices, its counters
    try:
        with open(store.log_path(sid), errors="replace") as f:
            done, usage, usd = last_turn(f, at, eng)
    except OSError:
        return 0.0
    if done is None or not any(usage.values()):
        return 0.0
    at = float(done.get("at") or 0)
    with store.edit(sid) as m:
        if float(m.get("estimated_at") or 0) == at:
            return 0.0                                  # this turn was already charged
        m["estimated_at"] = at
        m["estimated_usd"] = round(float(m.get("estimated_usd") or 0) + usd, 6)
        m["cost_usd"] = round(float(m.get("cost_usd") or 0) + usd, 6)
        store.add_usage(m, usage, usd, at or time.time(), engine=eng)
        # an engine that saves the cost of a turn it was told to stop keeps it in the thread's total: the next
        if engines.driver(eng).stopped_cost_saved(int(done.get("code") or 0)):
            csid = str(m.get("csid") or sid)            # turn takes this estimate off (turn_cost)
            tc = {"csid": csid, "total": store.thread_prev_cost(m, csid)}
            tc["estimated"] = round(store.thread_estimated(m, csid) + usd, 6)
            m["thread_cost"] = tc
    log.info("session %s: turn ended without a reported cost, %.2f $ estimated from its log", sid, usd)
    return usd
