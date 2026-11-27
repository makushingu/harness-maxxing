"""Engines: the coding agent CLI that runs Harness's turns (Claude Code by default).

ONE active engine for the whole of Harness (`config.engine`, Settings -> Engine): every session - archived ones too -,
agent, Jarvis, cron and Telegram message runs on it; switching it moves them all at their next message. There is no
per-session engine and no hidden fallback: what the active engine cannot do (CAPS) is greyed in the UI and refused by
the server with the reason, never run on another engine behind the user's back.

How an engine plugs in (docs/dev/ENGINES.md): the runner always speaks the same headless protocol - the one of
`claude -p --output-format stream-json --input-format stream-json` (flags, stdin user messages and control requests,
stdout events, exit codes). Claude Code speaks it natively; every other engine is an ADAPTER, a small program that
takes the same flags and stdin, drives its CLI and prints the same events (`python -m maxxing.engines.<id>`). The
rest of Harness (journal, costs, the UI, Telegram) does not change.

Each engine keeps its own thread in a session (a Claude Code thread id means nothing to OpenCode); the engine that
takes a session over reads what it missed from Harness's own history (runner `_catch_up`).

Stdlib only: imported by the turn runner.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

DEFAULT = "claude-code"

# Capabilities - what Harness supports TODAY with each engine (not everything the CLI could do one day). Claude Code
# has its row like the others and goes through the same code (active, command, caps): it is the reference of
# the protocol, so it needs no adapter. An engine `planned` is not selectable: its values are the TARGET of its
# adapter (shown greyed in Settings -> Engine), checked again when the adapter is written.
# Where each key is enforced: docs/dev/ENGINES.md section 3 (a key nobody reads is a promise: keep that table true).
#   status        ready | preview (works, young) | planned (in the matrix, not usable yet)
#   auth          how the engine signs in: subscription / api_key
#   resume        a session goes on in the same thread from one message to the next
#   steer         a new message can cut the running turn short (Steer)
#   inject        a message can be read by the running turn at its next step (Add to plan)
#   aside         side question on a fork of the thread
#   plan_mode     read-only turn that ends with a plan to approve
#   approvals     Harness asks the user before risky tools (mode Ask, agents' approvals)
#   modes         permission modes of Settings -> Sessions that work (bypass, acceptEdits, default, plan, sandbox, ask)
#   sandbox       walls around the turn: native (the engine's own) | none
#   memory        CLAUDE.md + memory.md: native (read by the engine) | injected (given by the adapter)
#   skills        the workspace skills (SKILL.md) are offered to the model
#   mcp           MCP servers of Harness (browser, devices, approvals, Settings -> MCP)
#   cost          reported (dollars per turn) | tokens (tokens only) | none
#   quotas        the plan's 5-hour / weekly usage
#   effort        reasoning effort levels
#   models        default (the engine's list) | provider (`provider/model`, any model of a provider)
#   images        pictures attached to a message are seen by the model
#   thinking      the model's reasoning is shown
#   agents        Harness agents (Agents page) may run on it
#   oneshot       short internal calls (titles, summaries, Team, commit messages: engines.quick)
#   via           providers other than its own a model may go through (`openrouter/vendor/model`)
CAPS: dict[str, dict] = {
    "claude-code": {
        "label": "Claude Code", "vendor": "Anthropic", "status": "ready", "auth": ["subscription", "api_key"],
        "resume": True, "steer": True, "inject": True, "aside": True, "plan_mode": True, "approvals": True,
        "modes": ["bypass", "acceptEdits", "default", "plan", "sandbox", "ask"], "sandbox": "native",
        "memory": "native", "skills": True, "mcp": True, "cost": "reported", "quotas": True,
        "effort": ["low", "medium", "high", "xhigh", "max"], "models": "default", "images": True, "thinking": True,
        "agents": True, "oneshot": True, "via": ["openrouter"],
    },
    "opencode": {
        "label": "OpenCode", "vendor": "open source (MIT)", "status": "preview", "auth": ["api_key"],
        "resume": True, "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
        "modes": ["bypass"], "sandbox": "none", "memory": "injected", "skills": True, "mcp": True,
        "cost": "reported", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": True,
        "agents": False, "oneshot": False, "via": [],
    },
    "codex": {
        "label": "Codex", "vendor": "OpenAI", "status": "planned", "auth": ["subscription", "api_key"],
        "resume": True, "steer": True, "inject": True, "aside": True, "plan_mode": True, "approvals": True,
        "modes": ["bypass", "acceptEdits", "default", "plan", "ask"], "sandbox": "native", "memory": "injected",
        "skills": True, "mcp": True, "cost": "tokens", "quotas": True, "effort": ["low", "medium", "high", "xhigh"],
        "models": "default", "images": True, "thinking": True, "agents": False, "oneshot": False,
        "via": ["openrouter"],
    },
}
ORDER = ("claude-code", "opencode", "codex")


def known(engine: str) -> bool:
    return engine in CAPS


def usable(engine: str) -> bool:
    return CAPS.get(engine, {}).get("status") in ("ready", "preview")


def caps(engine: str) -> dict:
    return CAPS.get(engine) or CAPS[DEFAULT]


def active(cfg: dict) -> str:
    """The engine of the whole of Harness (Settings -> Engine). Not usable (an id this version does not know, a
    planned engine): Claude Code - never another engine than the one shown as active."""
    e = str(cfg.get("engine") or DEFAULT)
    return e if usable(e) else DEFAULT


def state(engine: str, *parts: str) -> Path:
    from maxxing import config
    return config.state_dir("engines", engine, *parts)


def command(engine: str) -> list[str]:
    """argv[0..] that replaces `claude` for this engine (the adapter takes Claude Code's flags)."""
    if engine == DEFAULT:
        from maxxing.sessions import spawn
        return [spawn.claude_bin()]
    explicit = os.environ.get(f"MAXXING_ENGINE_{engine.upper().replace('-', '_')}_CMD")   # tests: a fake adapter
    if explicit:
        return explicit.split()
    return [sys.executable, "-m", f"maxxing.engines.{engine.replace('-', '_')}"]


_PROVIDER = re.compile(r"^[A-Za-z0-9._-]+/")      # `provider/model` (a Bedrock ARN has a ':' before its '/')
SMALL_ALIASES = {"haiku"}                         # a Claude alias meaning "the small model" (templates, Jarvis)
CLAUDE_ALIASES = {"haiku", "sonnet", "opus", "fable", "best", "default", "opusplan"}


def provider_of(model: str) -> str:
    """`openrouter/vendor/model` -> "openrouter"; a bare id -> "" (the engine's own provider)."""
    m = _PROVIDER.match(model or "")
    return m.group(0)[:-1] if m else ""


def model_fits(engine: str, model: str) -> bool:
    """Is `model` a model this engine runs? OpenCode: any `provider/model`; Claude Code and Codex: a bare id of their
    own provider, or `<provider>/...` of a provider listed in their `via`."""
    if not model:
        return True
    p = provider_of(model)
    if caps(engine)["models"] == "provider":
        return bool(p)
    if p:
        return p in caps(engine).get("via", ())
    if engine == DEFAULT:
        return True
    return not _claude_id(model)                  # Codex: its own ids, never a Claude one


def _claude_id(model: str) -> bool:
    m = model.strip().lower()
    return m.startswith("claude") or m.split("[", 1)[0] in CLAUDE_ALIASES


def settings_of(cfg: dict, engine: str) -> dict:
    """{model, small_model, favorites} of an engine. Claude Code's model is `default_model` (read in many places)."""
    own = (cfg.get("engines") or {}).get(engine) or {}
    out = {"model": str(own.get("model") or getattr(module(engine), "DEFAULT_MODEL", "") or ""),
           "small_model": str(own.get("small_model") or ""),
           "favorites": [str(f) for f in own.get("favorites") or [] if isinstance(f, str) and f.strip()]}
    if engine == DEFAULT:
        out["model"] = str(cfg.get("default_model") or "")
    return out


FAVORITES_MAX = 40
_MODEL_REF = re.compile(r"[\w.:@/+\[\]-]{1,200}")


def settings_changes(cfg: dict, engine: str, patch: dict) -> dict:
    """Config changes for an engine's {model?, small_model?, favorites?} (ValueError: a model it cannot run)."""
    if engine not in CAPS:
        raise ValueError(f"Unknown engine: {engine}")
    cur = dict(cfg.get("engines") or {})
    own = dict(cur.get(engine) or {})
    out: dict = {}
    for k in ("model", "small_model"):
        if k in patch and patch[k] is not None:
            v = str(patch[k]).strip()
            if v and (not _MODEL_REF.fullmatch(v) or not model_fits(engine, v)):
                raise ValueError(f"Not a model {caps(engine)['label']} runs: {v}")
            if k == "model" and engine == DEFAULT:
                out["default_model"] = v
            else:
                own[k] = v
    if patch.get("favorites") is not None:
        favs: list[str] = []
        for f in patch["favorites"]:
            f = str(f).strip()
            if not f or f in favs:
                continue
            if not _MODEL_REF.fullmatch(f) or not model_fits(engine, f):
                raise ValueError(f"Not a model {caps(engine)['label']} runs: {f}")
            favs.append(f)
        own["favorites"] = favs[:FAVORITES_MAX]
    if own != (cur.get(engine) or {}):
        cur[engine] = own
        out["engines"] = cur
    return out


def resolve_model(engine: str, ref: str, cfg: dict, *, small: bool = False) -> str:
    """The model a turn of `engine` really gets for `ref` (a session's, an agent's, a cron's choice): `ref` when it is
    one of the engine's, else the engine's small model for a "small" alias (`haiku` of a template) or when `small`,
    else its default model ("" = the engine's own default)."""
    ref = (ref or "").strip()
    st = settings_of(cfg, engine)
    if ref and model_fits(engine, ref) and not (engine != DEFAULT and ref.lower() in SMALL_ALIASES):
        return ref
    if small or ref.lower() in SMALL_ALIASES:
        if st["small_model"] and model_fits(engine, st["small_model"]):
            return st["small_model"]
        if engine == DEFAULT:
            return "haiku"
    return st["model"] if model_fits(engine, st["model"]) else ""


def thread_key(engine: str, model: str) -> str:
    """Which thread of a session a turn continues: one per engine, and one more per outside provider of an engine
    with its own provider (Claude Code on OpenRouter: Anthropic's signed reasoning blocks do not cross providers)."""
    p = provider_of(model)
    return f"{engine}@{p}" if p and caps(engine)["models"] != "provider" else engine


def thread_engine(meta: dict) -> str:
    """The engine that owns the session's current thread (meta `csid_engine`, a thread key)."""
    return str(meta.get("csid_engine") or DEFAULT).split("@", 1)[0]


def unsupported(engine: str, *, plan: bool = False, mode: str = "", agent: bool = False, approvals: bool = False,
                sandbox: bool = False) -> str:
    """Why this turn cannot run on `engine` ("" = it can): the turn is refused with that reason, never moved to
    another engine (the user changes the setting, or switches engine)."""
    c = caps(engine)
    if plan and not c["plan_mode"]:
        return "plan mode"
    if agent and not c["agents"]:
        return "agents"
    if approvals and not c["approvals"]:
        return "asking before risky actions (mode Ask, an agent's approvals)"
    if sandbox and c["sandbox"] == "none":
        return "the sandbox"
    if mode and mode not in c["modes"]:
        return f"the permission mode {mode}"
    return ""


def module(engine: str):
    """The module of an engine (`maxxing.engines.<id>`: `info(cfg, keys)`, optional `install()`, `models()`), None for
    an engine without one yet (planned). Same shape for every engine, Claude Code included (engines/claude_code.py)."""
    if engine not in CAPS:
        return None
    import importlib
    try:
        return importlib.import_module(f"maxxing.engines.{engine.replace('-', '_')}")
    except ImportError:
        return None


def runner_caps(engine: str) -> list[str]:
    """What the runner tells the server it may signal for this turn (service.steer / service.inject)."""
    c = caps(engine)
    return [x for x in ("steer", "inject") if c.get(x)]


def which(name: str) -> str | None:
    return shutil.which(name)
