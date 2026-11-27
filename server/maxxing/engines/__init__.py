"""Engines: the coding agent CLI that runs a session's turns (Claude Code by default).

Off unless Settings -> Features -> Engines is on (`engines_feature`): every turn then runs Claude Code exactly as
before. When it is on, a session keeps the engine it was created with (meta `engine`; empty = the server default
`config.engine`, itself "claude-code" unless changed).

How an engine plugs in (docs/dev/ENGINES.md): the runner always speaks the same headless protocol - the one of
`claude -p --output-format stream-json --input-format stream-json` (flags, stdin user messages and control requests,
stdout events, exit codes). Claude Code speaks it natively; every other engine is an ADAPTER, a small program that
takes the same flags and stdin, drives its CLI and prints the same events (`python -m maxxing.engines.<id>`). The
rest of Harness (journal, costs, the UI, Telegram) does not change. What an engine cannot do is said by its
capabilities (CAPS, the matrix shown in Settings -> Engine): the UI hides or greys what is missing, the server
refuses it, nothing is simulated silently.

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
# has its row like the others and goes through the same code (for_session, command, caps): it is the reference of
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
#   oneshot       short internal calls (titles, summaries, Team, commit messages) - else they stay on Claude Code
CAPS: dict[str, dict] = {
    "claude-code": {
        "label": "Claude Code", "vendor": "Anthropic", "status": "ready", "auth": ["subscription", "api_key"],
        "resume": True, "steer": True, "inject": True, "aside": True, "plan_mode": True, "approvals": True,
        "modes": ["bypass", "acceptEdits", "default", "plan", "sandbox", "ask"], "sandbox": "native",
        "memory": "native", "skills": True, "mcp": True, "cost": "reported", "quotas": True,
        "effort": ["low", "medium", "high", "xhigh", "max"], "models": "default", "images": True, "thinking": True,
        "agents": True, "oneshot": True,
    },
    "opencode": {
        "label": "OpenCode", "vendor": "open source (MIT)", "status": "preview", "auth": ["api_key"],
        "resume": True, "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
        "modes": ["bypass"], "sandbox": "none", "memory": "injected", "skills": True, "mcp": True,
        "cost": "reported", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": True,
        "agents": False, "oneshot": False,
    },
    "codex": {
        "label": "Codex", "vendor": "OpenAI", "status": "planned", "auth": ["subscription", "api_key"],
        "resume": True, "steer": True, "inject": True, "aside": True, "plan_mode": True, "approvals": True,
        "modes": ["bypass", "acceptEdits", "default", "plan", "ask"], "sandbox": "native", "memory": "injected",
        "skills": True, "mcp": True, "cost": "tokens", "quotas": True, "effort": ["low", "medium", "high", "xhigh"],
        "models": "default", "images": True, "thinking": True, "agents": False, "oneshot": False,
    },
}
ORDER = ("claude-code", "opencode", "codex")


def known(engine: str) -> bool:
    return engine in CAPS


def usable(engine: str) -> bool:
    return CAPS.get(engine, {}).get("status") in ("ready", "preview")


def caps(engine: str) -> dict:
    return CAPS.get(engine) or CAPS[DEFAULT]


def feature_on(cfg: dict) -> bool:
    return bool(cfg.get("engines_feature"))


def default_engine(cfg: dict) -> str:
    e = str(cfg.get("engine") or DEFAULT)
    return e if usable(e) else DEFAULT


def for_session(meta: dict, cfg: dict) -> str:
    """The engine that runs this session's turns: Claude Code unless the feature is on."""
    if not feature_on(cfg):
        return DEFAULT
    e = str(meta.get("engine") or "") or default_engine(cfg)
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


def model_fits(engine: str, model: str) -> bool:
    """Is `model` a model of this engine? A session's model belongs to its engine: a Claude id given to OpenCode, or
    an OpenCode `provider/model` given to Claude Code (a turn that falls back on it), is never passed on."""
    if not model:
        return True
    provider = bool(_PROVIDER.match(model))
    if caps(engine)["models"] == "provider":
        return provider
    if engine == DEFAULT:
        return not provider
    return False                                  # its own list (Codex): its adapter will say which ids are its own


def thread_engine(meta: dict) -> str:
    """The engine that owns the session's current thread (meta `csid`): each engine keeps its own thread
    (Runner._switch_thread), a Claude Code thread id means nothing to OpenCode and the other way round."""
    return str(meta.get("csid_engine") or meta.get("engine") or DEFAULT)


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
