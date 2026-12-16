"""Side questions: ask Claude about a session without interrupting it.

The question runs in a throwaway copy of the session's Claude thread (`--resume <csid> --fork-session
--no-session-persistence`): Claude knows the whole conversation, but nothing is written - the running turn,
the queue and the thread are untouched, and the exchange is not added to the session log. Read-only
(`--permission-mode plan`). One side question at a time per session, two in all (each is a claude
process next to the running turn: memory on a small server).
"""
from __future__ import annotations

import json
import math
import subprocess
import threading
import time

from .. import config
from . import spawn, store
from maxxing import engines
from .runner import Runner
from .service import SessionError, _require

ASK_TIMEOUT_S = 240
MAX_PARALLEL = 2
QUESTION_MAX = 8000

ASK_PREFACE = ("[Side question from the user, answered apart: your main task goes on in another process and this "
               "exchange is not part of it. Answer from what you already know of this conversation - briefly, in "
               "the user's language. Change nothing; use a read-only tool only if you really need to check "
               "something.]\n\n")

_lock = threading.Lock()
_busy: set[str] = set()


def ask(sid: str, question: str) -> dict:
    """-> {answer, cost_usd, duration_ms}. 413 over QUESTION_MAX characters (never cut), 409 when the session has no Claude thread yet or is already
    answering a side question or its thread is on an engine without side questions (engines.CAPS `aside`), 429 when two side questions are running.

    `fresh` is only cleared when a turn ends: while the first turn of a thread runs (a new session, or the thread
    that follows a compaction) the thread is already on disk and can be asked about."""
    m = _require(sid)
    question = (question or "").strip()
    if not question:
        raise SessionError(400, "empty", "Empty question")
    if len(question) > QUESTION_MAX:                    # never cut: the end would be lost without a word
        raise SessionError(413, "too_long", f"Side question too long ({len(question)} characters, at most "
                                            f"{QUESTION_MAX}): shorten it.")
    from .. import engines
    eng = engines.of_session(m, config.load_config())   # the engine of its next turns (its own, else Harness's)
    if not engines.caps(eng)["aside"]:
        raise SessionError(409, "engine_unsupported",
                           f"Side questions are not available with {engines.caps(eng)['label']}.")
    if engines.thread_engine(m) != eng:                 # its thread is another engine's (`csid_engine` is a thread
        # key: `claude-code@openrouter` is still Claude Code's, asked with the session's own model)
        raise SessionError(409, "no_thread", f"Nothing to ask about yet: {engines.caps(eng)['label']} has not "
                                             "answered in this session since the engine changed.")
    csid = m.get("csid")
    first = bool(m.get("fresh", True))                  # no turn of this thread has ended yet
    if not csid or (first and m.get("state") != "running"):
        raise SessionError(409, "no_thread", "Nothing to ask about yet: this session has not answered once.")
    cfg = config.load_config()
    cwd = Runner._cwd(cfg, m)
    if cwd is None:
        raise SessionError(409, "no_topic", "The topic folder of this session no longer exists.")
    with _lock:
        if sid in _busy:
            raise SessionError(409, "busy", "A side question is already being answered for this session.")
        if len(_busy) >= MAX_PARALLEL:
            raise SessionError(429, "throttled", "Two side questions are already running - try again in a moment.")
        _busy.add(sid)
    try:
        out = _run(m, csid, cwd, cfg, question, first)
        try:
            store.update(sid, cache_at=time.time())      # the fork read the thread: its prompt cache is warm again
        except KeyError:                                 # the session was deleted while Claude answered
            pass
        return out
    finally:
        with _lock:
            _busy.discard(sid)


def _run(m: dict, csid: str, cwd: str, cfg: dict, question: str, first: bool = False) -> dict:
    model = (m.get("model") or cfg.get("default_model") or "").strip()
    # an agent's session: its thread is read inside the agent's own walls (secrets, private paths, rules, keys)
    from maxxing import agents
    menv = m.get("env") or {}
    agent = agents.run_settings(m.get("path") or "", menv.get("MAXXING_AGENT_OUTSIDE") == "1",
                                group=str(menv.get("MAXXING_AGENT_GROUP") or ""), manager=agents.manager_turn(m))
    walls = spawn.base_policy(cfg).merged(agent.get("policy"))
    from .runner import effective_mode
    if effective_mode(m, cfg) == "sandbox" and (not agent or agent.get("manager") or not agent.get("sandbox")):
        # a topic in mode sandbox: the copy of its thread reads inside the topic's walls, as its turns do
        from maxxing import agent_guard
        if not agent_guard.available()["ok"]:
            raise SessionError(409, "sandbox_unavailable", "The sandbox of this topic is not available on this server.")
        topic = agents.topic_of(m.get("path") or "") if agent else str(m.get("path") or "")
        walls = walls.merged(agent_guard.topic_policy(topic, cwd))
    walls.allow = []                                    # its deny rules only: a question pre-allows nothing
    t0 = time.time()
    res = engines.driver(engines.thread_engine(m)).fork_ask(
        csid, ASK_PREFACE + question, cwd=cwd, model=model, policy=walls, env_extra=menv,
        keys=agent.get("keys") if agent else None, path=str(m.get("path") or ""), timeout=ASK_TIMEOUT_S,
        tools_off=list(agent.get("tools_off") or []), budget_usd=agent.get("budget_usd"))   # its limits stay
    if res.get("timeout"):
        raise SessionError(504, "timeout", f"No answer after {ASK_TIMEOUT_S} s.")
    if res.get("spawn_failed"):
        raise SessionError(500, "spawn_failed", res["error"])
    answer = res["text"].strip()
    if not res["ok"] or not answer:
        detail = answer or res["error"] or f"exit code {res.get('rc')}"
        if first and engines.driver(engines.thread_engine(m)).start_failure(1, detail, []) == "thread_lost":
            raise SessionError(409, "no_thread", "This session is only starting: ask again in a few seconds.")
        raise SessionError(502, "ask_failed", f"The side question failed: {detail}")
    # the fork starts from the thread's running total: only the increase is this question's cost
    cost = store.turn_cost(res["cost"], store.thread_prev_cost(m, csid), store.thread_estimated(m, csid))
    ms = res["duration_ms"] or (time.time() - t0) * 1000
    return {"answer": answer, "cost_usd": round(cost, 4), "duration_ms": int(ms)}
