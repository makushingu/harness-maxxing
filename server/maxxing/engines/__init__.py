"""Engines: the coding agent CLI that runs Harness's turns (Claude Code by default).

ONE active engine for the whole of Harness (`config.engine`, Settings -> Engine): every session - archived ones too -,
agent, Jarvis, cron and Telegram message runs on it; switching it moves them all at their next message. There is no
per-session engine and no hidden fallback: what the active engine cannot do (CAPS) is greyed in the UI and refused by
the server with the reason, never run on another engine behind the user's back.

How an engine plugs in (docs/dev/ENGINES.md): outside this package no file knows the format of an engine. The runner
gives a driver (`Engine`, engines/contract.py) a TurnSpec, starts the process the driver launches, writes the driver's
commands to it and reads Harness events from its output (the driver's `Stream`). Claude Code's driver translates its
CLI's own protocol in the runner's process; an engine whose CLI must be driven by a program of ours has a HELPER
(engines/helper.py: `python -m maxxing.engines.<id>`), which speaks Harness's own protocol and whose driver is a
`HelperEngine`. The rest of Harness (journal, costs, the UI, Telegram) reads Harness events only.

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
# has its row like the others and goes through the same code (active, command, caps), with a driver of its own. An
# engine `planned` is not selectable: its values are the TARGET of its driver (shown greyed in Settings -> Engine),
# checked again when the driver is written.
# Where each key is enforced: docs/dev/ENGINES.md section 3 (a key nobody reads is a promise: keep that table true).
#   status        ready | beta (works, young: Settings -> Engine says what changes with it) | planned (in the matrix,
#                 not usable yet). `preview` in a dropped module is read as `beta`
#   rules         native (the engine applies Harness's deny rules, "Protect the secrets", an agent's forbidden tools and
#                 own rules itself, in every mode) | sandbox (only inside Harness's Sandbox mode, by the walls: outside
#                 it a session runs with no rule applied and an agent that has rules of its own is refused)
#   auth          how the engine signs in: subscription / api_key
#   resume        a session goes on in the same thread from one message to the next
#   steer         a new message can cut the running turn short (Steer)
#   inject        a message can be read by the running turn at its next step (Add to plan)
#   aside         side question on a fork of the thread
#   plan_mode     read-only turn that ends with a plan to approve
#   approvals     Harness asks the user before risky tools (mode Ask, agents' approvals)
#   modes         permission modes of Settings -> Sessions that work (bypass, acceptEdits, default, plan, sandbox, ask)
#   sandbox       walls around the turn: native (the engine's own, fed by Harness) | harness (Harness puts the
#                 whole engine in bubblewrap: engines/sandbox.py - the default of a new engine) | none
#   memory        CLAUDE.md + memory.md: native (read by the engine) | injected (given by its helper)
#   skills        the workspace skills (SKILL.md) are offered to the model
#   mcp           MCP servers of Harness (browser, devices, approvals, Settings -> MCP)
#   cost          reported (dollars per turn) | estimated (its tokens at the list prices of OpenRouter's
#                 catalogue) | tokens (tokens only) | none
#   quotas        the plan's 5-hour / weekly usage
#   effort        reasoning effort levels
#   models        default (the engine's list) | provider (`provider/model`, any model of a provider)
#   images        pictures attached to a message are seen by the model
#   thinking      the model's reasoning is shown
#   agents        Harness agents (Agents page) may run on it
#   subagents     the agents of a topic marked "callable from its sessions" are offered to the model
#   ask_user      the model can ask the user a question with choices in the middle of a turn
#   voice         the voice mode can talk through it (a kept process answering short messages in a row)
#   oneshot       short internal calls (titles, summaries, Team, commit messages: engines.quick)
#   via           providers other than its own a model may go through (`openrouter/vendor/model`)
#
# Each engine module declares its own row (`CAPS`), next to its driver: an engine is ONE module of this package
# (`engines/<id>.py`: ID, LABEL, CAPS, Driver...) or one dropped in the workspace (`<workspace>/engines/<id>/engine.py`),
# found by `registry()` - there is no list of engines to edit. A module that cannot be loaded, or whose CAPS lack a
# key, is not an engine: it is named with the reason in `problems()` (maxxing doctor, Settings -> Engine), never
# skipped in silence.
CAP_KEYS = ("label", "vendor", "status", "rules", "auth", "resume", "steer", "inject", "aside", "plan_mode", "approvals",
            "modes", "sandbox", "memory", "skills", "mcp", "cost", "quotas", "effort", "models", "images",
            "thinking", "agents", "oneshot", "via", "subagents", "ask_user", "voice")
# No key is a silent promise. ENFORCED: the server refuses or says what the engine cannot do (where, below);
# the others are SHOWN in the matrix of Settings -> Engine (what the user reads before choosing an engine).
# tests/test_engine_boundary.py checks both lists against the keys and the UI.
CAP_ENFORCED = {
    "status": "active()", "rules": "unsupported (an agent's own rules), limits (a note), Driver.enforces",
    "steer": "runner_caps", "inject": "runner_caps", "aside": "sessions/aside.py",
    "plan_mode": "unsupported", "approvals": "unsupported", "modes": "unsupported", "sandbox": "unsupported",
    "agents": "unsupported", "cost": "unsupported (a budget needs a cost)", "oneshot": "quick",
    "models": "model_fits", "via": "model_fits", "effort": "api/engines (the levels offered)",
    "images": "limits (a note: pictures are given as files)", "mcp": "limits (the Harness Browser, devices)",
    "subagents": "limits (the topic's agents are not offered)", "voice": "voicecall (refused with the reason)",
}
CAP_SHOWN = ("label", "vendor", "auth", "resume", "memory", "skills", "quotas", "thinking", "ask_user")

SHIPPED = ("maxxing_code", "claude_code", "opencode", "codex", "kimi", "deepseek_harness", "qwen",
           "copilot", "vibe", "grok", "antigravity", "unharnessed")      # this package's engine modules, in the order of the UI
PLUGIN_FILE = "engine.py"                             # <workspace>/engines/<id>/engine.py

_REG: dict = {"caps": None, "modules": {}, "problems": {}}


def _plugin_files() -> list[Path]:
    try:
        from maxxing import config
        root = Path(config.workspace()) / "engines"
    except Exception:  # noqa: BLE001 - no workspace yet (first start): the shipped engines only
        return []
    return sorted(root.glob(f"*/{PLUGIN_FILE}")) if root.is_dir() else []


def _status(v) -> str:
    """A status as the registry keeps it: `preview` (the word before `beta`) is `beta`."""
    return "beta" if v == "preview" else v


def _check(mod, name: str) -> str:
    """Why a module is not an engine ("" = it is)."""
    for attr in ("ID", "LABEL", "CAPS", "Driver"):
        if not hasattr(mod, attr):
            return f"no `{attr}`"
    caps_, eid = mod.CAPS, str(mod.ID)
    if not isinstance(caps_, dict) or not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", eid):
        return "`ID` must be lower-case letters, digits and dashes; `CAPS` a dict"
    missing = [k for k in CAP_KEYS if k not in {**caps_, "label": 1, "rules": 1}]   # (`rules`: a module written before it)
    if missing:
        return "CAPS lack " + ", ".join(missing)
    if _status(caps_["status"]) not in ("ready", "beta", "planned"):
        return "CAPS `status` must be ready, beta or planned"
    if caps_.get("rules", "sandbox") not in ("native", "sandbox"):
        return "CAPS `rules` must be native or sandbox"
    from maxxing.engines import contract
    drv = mod.Driver
    if not (isinstance(drv, type) and issubclass(drv, contract.Engine)):
        return "`Driver` is not a contract.Engine"
    if getattr(mod, "PROTOCOL", contract.VERSION) != contract.VERSION:
        return f"written for protocol {getattr(mod, 'PROTOCOL', None)}, this Harness speaks {contract.VERSION}"
    return ""


def registry() -> dict[str, dict]:
    """{engine id: its CAPS row}, shipped engines first (SHIPPED), then the workspace's, by id. Loaded once."""
    if _REG["caps"] is not None:
        return _REG["caps"]
    import importlib
    import importlib.util
    caps_: dict[str, dict] = {}
    _REG["caps"] = caps_                          # (set first: a module that asks for the registry while loading)
    found: list[tuple[str, object]] = []
    for name in SHIPPED:
        try:
            found.append((name, importlib.import_module(f"maxxing.engines.{name}")))
        except Exception as e:  # noqa: BLE001 - said, never hidden
            _REG["problems"][name] = f"{type(e).__name__}: {e}"[:300]
    for f in _plugin_files():
        name = f.parent.name
        try:
            spec = importlib.util.spec_from_file_location(f"maxxing_engine_{name.replace('-', '_')}", f)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            found.append((name, mod))
        except Exception as e:  # noqa: BLE001
            _REG["problems"][name] = f"{type(e).__name__}: {e}"[:300]
    for name, mod in found:
        why = _check(mod, name)
        if not why and mod.ID in caps_:
            why = f"another engine already has the id {mod.ID}"
        if why:
            _REG["problems"][name] = why
            continue
        # (a module without `rules` claims nothing: its rules hold inside the Sandbox only)
        caps_[mod.ID] = {"label": mod.LABEL, "rules": "sandbox", **mod.CAPS, "status": _status(mod.CAPS["status"])}
        _REG["modules"][mod.ID] = mod
    return caps_


def secret_paths(home: Path) -> list[Path]:
    """What every engine keeps outside the state folder and no sandboxed agent may read: its sign-in, its
    transcripts (each module's `secret_paths(home)`; the state folder, where Harness gives an engine a home of its
    own, is already closed as a whole)."""
    out: list[Path] = []
    for eid in registry():
        fn = getattr(module(eid), "secret_paths", None)
        if fn:
            try:
                out += [Path(p) for p in fn(home)]
            except Exception:  # noqa: BLE001 - a broken plugin never opens the walls of the others
                continue
    return out


def problems() -> dict[str, str]:
    """{module or folder name: why it is not an engine} (maxxing doctor, Settings -> Engine)."""
    registry()
    return dict(_REG["problems"])


def reload() -> None:
    """Forget the registry (tests; after an engine was dropped in the workspace)."""
    _REG.update(caps=None, modules={}, problems={})
    _DRIVERS.clear()


def __getattr__(name: str):
    if name == "CAPS":                            # `engines.CAPS`: the registry, as a dict
        return registry()
    if name == "ORDER":
        return tuple(registry())
    raise AttributeError(name)


def known(engine: str) -> bool:
    return engine in registry()


def usable(engine: str) -> bool:
    return registry().get(engine, {}).get("status") in ("ready", "beta")


def caps(engine: str) -> dict:
    r = registry()
    return r.get(engine) or r[DEFAULT]


def active(cfg: dict) -> str:
    """The engine of the whole of Harness (Settings -> Engine). Not usable (an id this version does not know, a
    planned engine): Claude Code - never another engine than the one shown as active."""
    e = str(cfg.get("engine") or DEFAULT)
    return e if usable(e) else DEFAULT


def of_session(meta: dict, cfg: dict) -> str:
    """The engine the next turns of a session run on: its own choice (meta `engine_choice`, the chat's picker) while
    this version can run it, else the engine of the whole of Harness (Settings -> Engine)."""
    e = str((meta or {}).get("engine_choice") or "")
    return e if e and usable(e) else active(cfg)


def state(engine: str, *parts: str) -> Path:
    from maxxing import config
    return config.state_dir("engines", engine, *parts)


def command(engine: str) -> list[str]:
    """The program of an engine: Claude Code's executable, or the helper of another engine (`python -m
    maxxing.engines.<id>`, which speaks Harness's helper protocol; MAXXING_ENGINE_<ID>_CMD replaces it in tests)."""
    if engine == DEFAULT:
        from maxxing.engines import claude_code
        return [claude_code.claude_bin()]
    explicit = os.environ.get(f"MAXXING_ENGINE_{engine.upper().replace('-', '_')}_CMD")   # tests: a fake helper
    if explicit:
        return explicit.split()
    return [sys.executable, "-m", "maxxing.engines", engine]      # engines/__main__.py: the module's `main`


_PROVIDER = re.compile(r"^[A-Za-z0-9._-]+/")      # `provider/model` (a Bedrock ARN has a ':' before its '/')
SMALL_ALIASES = {"haiku"}                         # a Claude alias meaning "the small model" (templates, Jarvis)
CLAUDE_ALIASES = {"haiku", "sonnet", "opus", "fable", "best", "default", "opusplan"}


def provider_of(model: str) -> str:
    """`openrouter/vendor/model` -> "openrouter"; a bare id -> "" (the engine's own provider)."""
    m = _PROVIDER.match(model or "")
    return m.group(0)[:-1] if m else ""


def model_fits(engine: str, model: str) -> bool:
    """Is `model` a model this engine runs? OpenCode: any `provider/model`; another engine that names its key
    providers (its module's PROVIDERS): `provider/model` of one of them; Claude Code and Codex: a bare id of their
    own provider, or `<provider>/...` of a provider listed in their `via`."""
    if not model:
        return True
    p = provider_of(model)
    if caps(engine)["models"] == "provider":
        own = getattr(module(engine), "PROVIDERS", None)
        return bool(p) and (own is None or p in own)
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
_MODEL_REF = re.compile(r"(?!.*(?:^|/)-)[\w.:@/+\[\]-]{1,200}")   # no part starts with "-" (an option)


def settings_changes(cfg: dict, engine: str, patch: dict) -> dict:
    """Config changes for an engine's {model?, small_model?, favorites?} (ValueError: a model it cannot run)."""
    if engine not in registry():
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
            # Claude Code paid through another provider (openrouter/...): its small calls go there too, on its model
            # (no Claude sign-in to answer `haiku`); else Claude's small model
            return st["model"] if provider_of(st["model"]) and model_fits(engine, st["model"]) else "haiku"
    return st["model"] if model_fits(engine, st["model"]) else ""


def _through_provider(cfg: dict, m: str, small: bool) -> str:
    """An internal call of Claude Code paid through another provider (its model `openrouter/...` in Settings ->
    Engine): the Claude model it names (`haiku`, `sonnet`...) cannot be reached without a Claude sign-in, so it runs
    on that provider - its small model for a small one, else its model. "" = Claude Code is on its own provider."""
    st = settings_of(cfg, DEFAULT)
    if not provider_of(st["model"]) or (m and m == st["small_model"]):     # a Claude small model chosen: kept
        return ""
    if (small or m.lower().startswith("claude-haiku") or m.lower() in SMALL_ALIASES) and provider_of(st["small_model"]):
        return st["small_model"]
    return st["model"]


def thread_key(engine: str, model: str) -> str:
    """Which thread of a session a turn continues: one per engine, and one more per outside provider of an engine
    with its own provider (Claude Code on OpenRouter: Anthropic's signed reasoning blocks do not cross providers)."""
    p = provider_of(model)
    return f"{engine}@{p}" if p and caps(engine)["models"] != "provider" else engine


def thread_engine(meta: dict) -> str:
    """The engine that owns the session's current thread (meta `csid_engine`, a thread key)."""
    return str(meta.get("csid_engine") or DEFAULT).split("@", 1)[0]


def unsupported(engine: str, *, plan: bool = False, mode: str = "", agent: bool = False, approvals: bool = False,
                sandbox: bool = False, tools: tuple = ((), ()), guard: bool = False, budget: bool = False,
                own_deny: tuple | list = (), model: str = "") -> str:
    """Why this turn cannot run on `engine` ("" = it can): the turn is refused with that reason, never moved to
    another engine (the user changes the setting, or switches engine).
    `tools`: (the tool rules forbidden to the agent, the policy's deny rules): engines/rules.py. `guard`: the agent
    has rules of its own to check before each tool call (Policy.guard). `own_deny`: the part of the policy's deny
    rules that is the agent's own (the rest are Harness's: "Protect the secrets", the settings files). `model`: the
    model of the turn (a budget needs its price)."""
    c = caps(engine)
    from maxxing.engines import rules as R
    bad = [str(r) for r in [*tools[0], *tools[1]] if not R.parse(str(r))[0]]
    if bad:                                    # a typo in a rule is never "no rule": said, on every engine
        return "the rule " + ", ".join(f"`{b[:80]}`" for b in bad[:3]) + \
            " (not a rule Harness can read: `kind`, `kind(pattern)` or a tool's name - docs: Engines, Tool rules)"
    if budget and c["cost"] == "none":         # `budget`: the turn has a spending limit to respect
        return "a budget (this engine reports no cost: the spending of the turn cannot be known)"
    if budget and not driver(engine).can_price(model):
        return "a budget (this engine cannot put a price on this turn - a subscription sign-in or a model without a " \
               "list price: the spending of the turn cannot be known)"
    if plan and not c["plan_mode"]:
        return "plan mode"
    if agent and not c["agents"]:
        return "agents"
    if approvals and not c["approvals"]:
        return "asking before risky actions (mode Ask, an agent's approvals)"
    if sandbox and c["sandbox"] == "none":
        return "the sandbox"
    unwalled = c["rules"] == "sandbox" and not sandbox      # its rules hold inside Harness's Sandbox only
    if unwalled:
        if agent and (tools[0] or own_deny or guard):
            return ("an agent's own restrictions (forbidden tools, files it may not touch, rules checked before each "
                    "tool call) outside the Sandbox: this engine applies rules only inside Harness's Sandbox - turn on "
                    "the Sandbox for this agent, or use an engine that applies rules")
    else:
        if tools[0] or tools[1]:              # each driver says what its rules or the walls cannot apply
            left = driver(engine).unenforceable(list(tools[0]), list(tools[1]))
            if left:
                return "forbidding " + ", ".join(left[:5]) + " (this engine cannot apply that rule as written: " \
                    "docs, Engines -> Tool rules)"
        if guard and driver(engine).enforces().get("guard") == "none":
            return "an agent's own rules (checked before each tool call)"
    walled = sandbox and c["sandbox"] == "harness" and mode in ("acceptEdits", "default")
    if mode and mode not in c["modes"] and not walled:
        return f"the permission mode {mode}"
    return ""


def limits(engine: str, *, images: bool = False, subagents: bool = False, mcp: bool = False,
           rules: bool = False) -> list[str]:
    """What a turn asks that `engine` does less well than the user may think, said in the session (a note) instead
    of dropped in silence: the turn still runs. `images`: pictures are attached; `subagents`: the topic has agents
    callable from its sessions; `mcp`: Harness has MCP tools for this turn (the browser, devices, Settings -> MCP);
    `rules`: the turn runs outside the Sandbox with deny rules or "Protect the secrets" set."""
    c, label, out = caps(engine), caps(engine)["label"], []
    if images and not c["images"]:
        out.append(f"{label} does not see pictures: the attached ones are given to it as files only.")
    if subagents and not c["subagents"]:
        out.append(f"{label} cannot call this topic's agents from a session: they are not offered to it.")
    if mcp and not c["mcp"]:
        out.append(f"{label} takes no MCP server: the Harness Browser, the devices and the servers of Settings -> "
                   "MCP are not available in this turn.")
    if rules and c["rules"] == "sandbox":
        out.append(f"{label} does not apply the deny rules or Protect the secrets outside Sandbox mode.")
    return out


def forwarded_env() -> tuple[str, ...]:
    """The environment names of the engines (their binary, their test doubles) the runner unit must receive: each
    engine module declares its own (`FORWARDED_ENV`)."""
    out: list[str] = []
    for e in registry():
        mod = module(e)
        out += [n for n in getattr(mod, "FORWARDED_ENV", ()) if n not in out]
    out += [k for k in os.environ if k.startswith("MAXXING_ENGINE_") and k.endswith("_CMD") and k not in out]
    return tuple(out)


def module(engine: str):
    """The module of an engine (`info(cfg, keys)`, `Driver`, optional `install()`, `models()`...), None for an id
    that is not an engine. Same shape for every engine, Claude Code included (engines/claude_code.py)."""
    registry()
    return _REG["modules"].get(engine)


def install(engine: str) -> tuple[bool, str]:
    """Run an engine module's `install()` - one at a time per engine across the server and `maxxing` commands (the
    installs write their downloads to fixed paths of the engine's home): a second one is refused while one runs."""
    import fcntl

    from maxxing import config
    mod = module(engine)
    if mod is None or not hasattr(mod, "install"):
        return False, f"nothing to install for {engine}"
    fd = os.open(config.STATE / f".engine-install-{engine}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False, f"{caps(engine)['label']} is already being installed: try again when it is done"
        return mod.install()
    finally:
        os.close(fd)                           # (the lock goes with it)


class McpUnavailable(RuntimeError):
    """No engine of this installation keeps Harness's list of MCP servers."""


def mcp_store():
    """The MCP store: the module that keeps Harness's list of MCP servers and signs in to them (the interface:
    docs/dev/ENGINES.md, "The MCP store"), given by the first engine whose module has `mcp_store()`. Raises
    McpUnavailable with the reason when no engine keeps one."""
    for eid in registry():
        give = getattr(module(eid), "mcp_store", None)
        if give is not None:
            return give()
    raise McpUnavailable("No engine of this installation keeps the list of MCP servers (Settings -> MCP needs an "
                         "engine whose module gives `mcp_store()`; Claude Code does).")


def legacy():
    """The reader of the journals written before Harness stored its own events (they hold the raw output of the
    only engine there was): `legacy_events(line)`, `translate(line, seen)`, `legacy_skip(text)`,
    `legacy_windows(bytes)`, `tool_summary(name, input)`."""
    return module(DEFAULT)


_DRIVERS: dict = {}


def driver(engine: str):
    """The driver of an engine (engines/contract.py `Engine`): what the runner and the server talk to."""
    if engine not in _DRIVERS:
        mod = module(engine)
        if mod is None:
            why = problems().get(engine) or problems().get(engine.replace("-", "_")) or "no such engine"
            raise LookupError(f"The engine {engine} cannot be used: {why}")
        _DRIVERS[engine] = mod.Driver()               # every engine module has its Driver
    return _DRIVERS[engine]


def runner_caps(engine: str) -> list[str]:
    """What the runner tells the server it may signal for this turn (service.steer / service.inject)."""
    c = caps(engine)
    return [x for x in ("steer", "inject") if c.get(x)]


def quick(prompt: str, *, system: str = "", model: str = "", small: bool = True, timeout: float = 90,
          cwd: str | None = None, tools: tuple | list | None = (), add_dirs: tuple | list = (),
          append_system: str = "", guarded: bool = False, env_extra: dict | None = None) -> dict:
    """A short internal call on the active engine (titles, summaries, Team, commit messages, proposals): prompt in,
    text out, no saved thread, no MCP server. `model` "" = the engine's small model (`small`) or its default;
    a Claude alias given to another engine becomes that engine's small / default model (resolve_model).
    `tools`: the kinds of tools it may use (contract.TOOL_KINDS) - () none (default), ("read", "search") only
    those, None the engine's usual set. `system` replaces the engine's instructions, `append_system` adds to them.
    `guarded`: under Harness's base policy (the secrets stay unread).
    -> {ok, text, cost, duration_ms, error, engine, model} (+ `timeout` / `spawn_failed`: True)."""
    from maxxing import config, providers
    cfg = config.load_config()
    eng = active(cfg)
    m = resolve_model(eng, model, cfg, small=small and not model)
    if eng == DEFAULT and not provider_of(m) and _claude_id(m or "default"):
        m = _through_provider(cfg, m, small) or m
    out = {"ok": False, "text": "", "cost": 0.0, "duration_ms": 0, "error": "", "engine": eng, "model": m}
    if not caps(eng)["oneshot"]:
        out["error"] = f"{caps(eng)['label']} cannot answer short internal calls (Settings -> Engine)"
        return out
    if why := providers.missing_for(cfg, eng, m):
        out["error"] = why
        return out
    policy = None
    if guarded:
        from maxxing.sessions import spawn
        policy = spawn.base_policy(cfg)
    text = prompt.encode("utf-8", "replace").decode("utf-8")   # a lone surrogate cannot be written to the pipe
    out.update(driver(eng).quick(text, system=system, model=m, tools=tools, add_dirs=list(add_dirs),
                                 append_system=append_system, policy=policy, timeout=timeout,
                                 cwd=cwd or str(config.state_dir("quick")), env_extra=env_extra))
    return out


def which(name: str) -> str | None:
    return shutil.which(name)
