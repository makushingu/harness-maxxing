"""Engine fallback: an automatic turn stopped by its engine goes on with the next engine of a chain.

Off unless the owner sets a chain: config `engine_fallback` (Settings -> Engine), a scheduled job's `fallback`, an
agent's `fallback` (agent.json) - all empty by default. Only turns nobody watches (store.unattended: a scheduled
job's, an agent's run); the owner's conversations stay on the engine Harness runs (Settings -> Engine).

A chain is a list of entries `engine` or `engine:model` (`codex`, `opencode:local/qwen3:8b`), tried in order. When a
turn ends on its engine's usage limit or an API error (`Engine.failure_kind`: "limit" or "transient" - after the
automatic switch to another account of the same engine, engines/accounts.py), the runner queues CONTINUE_TEXT at the
head of the session's queue with the next entry not tried yet for that message: that turn runs on it. The session
keeps one thread per engine (runner._switch_thread): the new engine is given what was said before from Harness's
history, the prompt and what the stopped turn had done, so it carries on. Each entry is tried at most once per
message; when the chain is spent the failure is final and the usual retries apply (crons.retry_plan, agents'
limit retry). The engines themselves are untouched: this only chooses which one runs the next turn.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from . import config

log = logging.getLogger("maxxing.fallback")

MAX_CHAIN = 4                      # entries of a chain
KINDS = ("limit", "transient")     # Engine.failure_kind values that move to the next engine
SOURCE = "fallback"
CONTINUE_TEXT = ("{label} stopped before the end of this task ({why}). You take over: carry on with the task above "
                 "from where it stopped, and finish it.")
SHOWN = "Continued on {label} (engine fallback)."
WHY = {"limit": "its usage limit was reached", "transient": "an API or network error"}


class FallbackError(ValueError):
    pass


def parse(entry: Any) -> tuple[str, str] | None:
    """`engine` or `engine:model` -> (engine, model) when it is well formed (the engine may not be installed)."""
    from . import config
    s = str(entry or "").strip()
    eng, _, model = s.partition(":")
    eng, model = eng.strip(), model.strip()
    if not eng or len(eng) > 40 or not all(c.isalnum() or c in "-_" for c in eng):
        return None
    if model and not config.MODEL_RE.fullmatch(model):
        return None
    return eng, model


def clean(raw: Any, strict: bool = False) -> list[str]:
    """A chain as stored: a list of well formed entries without repeats, at most MAX_CHAIN. strict: refuse a bad
    one (FallbackError) instead of dropping it. A string is read as a comma separated list."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        raw = [x for x in raw.split(",")]
    if not isinstance(raw, list):
        if strict:
            raise FallbackError("fallback: a list of engines (`codex`, `opencode:provider/model`)")
        return []
    out: list[str] = []
    for x in raw:
        p = parse(x)
        if p is None:
            if strict and str(x or "").strip():
                raise FallbackError(f"fallback: {str(x)[:60]!r} is not `engine` or `engine:model`")
            continue
        e = f"{p[0]}:{p[1]}" if p[1] else p[0]
        if e not in out:
            out.append(e)
    if strict and len(out) > MAX_CHAIN:
        raise FallbackError(f"fallback: at most {MAX_CHAIN} engines")
    return out[:MAX_CHAIN]


def check_known(chain: list[str]) -> None:
    """Refuse (FallbackError) an entry whose engine this server does not know (a typo), or whose model that engine
    does not run (it would quietly run on its default model)."""
    from . import engines
    for e in chain:
        eng, _, model = e.partition(":")
        if not engines.known(eng):
            raise FallbackError(f"fallback: unknown engine {eng!r}")
        if model and not engines.model_fits(eng, model):
            raise FallbackError(f"fallback: {engines.caps(eng)['label']} does not run the model {model!r}")


def chain_for(meta: dict, cfg: dict, agent: dict | None = None) -> list[str]:
    """The chain of a session's turns: its own (a scheduled job's, kept in its meta), else its agent's, else the
    server's (config engine_fallback). [] = no fallback (the default everywhere)."""
    for src in (meta.get("fallback"), (agent or {}).get("fallback"), cfg.get("engine_fallback")):
        c = clean(src)
        if c:
            return c
    return []


def failure_kind(engine: str, text: str, error: str) -> str | None:
    """Why a turn of `engine` failed, as its own driver reads it (None: not worth another engine)."""
    from . import engines
    try:
        return engines.driver(engine).failure_kind(text or "", error or "")
    except Exception:  # noqa: BLE001 - an engine that cannot say: no fallback
        return None


def next_entry(chain: list[str], tried: list[str], engine: str, model: str) -> tuple[str, str] | None:
    """The first entry of the chain not tried yet for this message (nor the one that just failed), whose engine can
    run here (installed, ready or beta). An entry without a model is the engine whatever its model: it is used once
    that engine ran (`tried` holds `engine:model`), so a chain never loops between engines."""
    used = set(tried) | {engine, f"{engine}:{model}" if model else engine}
    used_engines = {t.split(":", 1)[0] for t in used}
    for e in chain:
        p = parse(e)
        if p is None or e in used or (not p[1] and p[0] in used_engines):
            continue
        if ready(p[0], p[1]):
            return p
    return None


def ready(eid: str, model: str = "") -> bool:
    """Can `eid` take a run over now: known, installed, signed in, its provider's key chosen (Settings -> Engine's
    own check, api/engines._engine) - the provider of `model` when the entry names one, not the one of the engine's
    default model. An engine not set up is skipped, never handed a run it would refuse."""
    from . import engines, providers
    if not engines.usable(eid):
        return False
    try:
        from .api import engines as api_engines
        cfg = config.load_config()
        needs = list(api_engines._engine(eid, cfg, api_engines._keys())["needs"])
        if model and engines.provider_of(model):
            return not [n for n in needs if n != "key"] and not providers.missing_for(cfg, eid, model)
        return not needs
    except Exception:   # noqa: BLE001 - an engine whose state cannot be read is not ready
        return False


def plan(meta: dict, cfg: dict, agent: dict | None, item: dict, engine: str, model: str, text: str,
         error: str, refused: bool = False) -> dict | None:
    """After a failed turn of an unattended session: the item to queue first (it runs on the next engine), or None.
    refused: the engine refused the turn before it started (a capability it lacks): the next one is tried too."""
    from . import engines
    from .sessions import store
    if not store.unattended(meta) or item.get("kind") not in (None, "user"):
        return None
    chain = chain_for(meta, cfg, agent)
    if not chain:
        return None
    kind = "refused" if refused else failure_kind(engine, text, error)
    if kind not in KINDS and kind != "refused":
        return None
    tried = list((item.get("fallback") or {}).get("tried") or [])
    tried.append(f"{engine}:{model}" if model else engine)
    if len(tried) > MAX_CHAIN:      # the first engine and every entry of the longest chain: spent
        return None
    nxt = next_entry(chain, tried, engine, model)
    if nxt is None:
        return None
    eng, mdl = nxt
    frm = engines.caps(engine)["label"]
    to = engines.caps(eng)["label"]
    why = WHY.get(kind, "it cannot run this turn")
    keep = {k: item[k] for k in ("refs", "silent_ok", "relay") if item.get(k)}
    to_m = to + (f" ({mdl})" if mdl else "")
    said = CONTINUE_TEXT.format(label=frm, why=why)
    files: list = []
    if kind == "refused":           # the engine never started: the next one has not seen the task, it gets it whole
        said, files = str(item.get("text") or "") or said, list(item.get("attachments") or [])
    return {"text": said, "attachments": files, "source": SOURCE, "kind": "user",
            "at": time.time(), "sender": {"kind": "system"}, "shown": SHOWN.format(label=to_m), **keep,
            "fallback": {"engine": eng, "model": mdl, "tried": tried, "from": engine, "why": kind,
                         "note": f"{frm} stopped ({why}): {to_m} carries on with this task (engine fallback)."}}


def pick(item: dict, engine: str, model: str, own_model: str, agent_model: str, cfg: dict) -> tuple[str, str]:
    """The engine and model of a turn: the fallback item's when it carries one (its model when that engine runs it, else the session's or the
    agent's when it fits that engine, else that engine's default), else the ones the runner chose."""
    from . import engines
    fb = item.get("fallback") if isinstance(item.get("fallback"), dict) else None
    eng = str((fb or {}).get("engine") or "")
    if not eng or not engines.usable(eng):
        return engine, model
    mdl = str(fb.get("model") or "").strip()
    if mdl and engines.model_fits(eng, mdl):
        return eng, mdl
    if own_model and engines.model_fits(eng, own_model):
        return eng, own_model
    return eng, engines.resolve_model(eng, agent_model, cfg)


def handed(meta: dict, at: float | None) -> bool:
    """Did the turn that started at `at` hand its task to the next engine (runner._fallback marks it)? Its end is not
    the run's result: the turn that carries on gives it."""
    mark = meta.get("fallback_after")
    return isinstance(mark, (int, float)) and isinstance(at, (int, float)) and abs(float(mark) - float(at)) < 1e-6
