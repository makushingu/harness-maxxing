"""Kimi Code helper: runs a Harness turn with Moonshot AI's Kimi Code CLI.

    python -m maxxing.engines kimi           (Harness's helper protocol: engines/helper.py)

Kimi Code is driven over the Agent Client Protocol (`kimi acp`, engines/acp.py): its print mode takes the message on
its command line and does not say what a turn used. One run per message; the message, the MCP servers and their
secrets go on its stdin.

Its own: each Harness thread gets a Kimi home of its own (<state>/engines/kimi/homes/<thread>: KIMI_CODE_HOME), which
holds its sessions and the one file Kimi reads its instructions from (AGENTS.md: the folder's CLAUDE.md, its imports,
the turn's instructions, the skills) - two sessions never share instructions. The model is given by environment
(KIMI_MODEL_*: nothing is written to a config file, the key included). Its mode is "yolo" (it asks nothing): what a
turn may do is Harness's walls in Sandbox mode (CAPS `rules: "sandbox"`). Its own scheduler and self-update are off
(a run lasts one message; the version is pinned).

Not carried by its protocol, so declared: no token count per model call and no cost (COST_KIND "none": a budget is
refused); a turn's usage is the size of its context. Stdlib only.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from maxxing.engines import acp, helper

ID, LABEL = "kimi", "Kimi Code"
PROTOCOL = 2
PROVIDERS = ("openrouter", "moonshotai", "kimi-code-plan-global")                 # key providers it accepts (providers.KEY_PROVIDERS)
CAPS: dict = {
    "vendor": "Moonshot AI", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True,
    "cost": "none", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": True,
    "agents": True, "oneshot": True, "via": [], "subagents": False, "ask_user": False, "voice": True,
}
FORWARDED_ENV = ("MAXXING_KIMI_BIN", "FAKE_KIMI_DIR")    # what the runner unit receives (the binary, the test double)
PIN = "2.8.1"                                # the Kimi Code version Harness was tested with
PACKAGE = "@moonshot-ai/kimi-code"
NODE_MIN = (22, 19, 0)                       # what that version asks of Node.js
ADAPTER_VERSION = "1"
COST_KIND = "none"
DEFAULT_MODEL = "openrouter/moonshotai/kimi-k2.7-code"
VENDOR_MODELS = "openrouter/moonshotai/"     # its vendor's models in the catalogue (the chat's list)
WINDOW = 262_144
API_DOMAINS = ["openrouter.ai", "api.moonshot.ai", "api.kimi.ai"]
NOTE = ["It reports no cost and no tokens per call: budgets are refused and the usage shown is the size of the "
        "context.",
        "Its own scheduled tasks are off: use Harness's scheduled jobs."]

# Kimi's tool -> (kind, {its input field: Harness's}); the tool keeps its own name
_PATH = {"path": "file_path"}
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "Bash": ("shell", {}),
    "Read": ("read", {**_PATH, "line_offset": "offset", "n_lines": "limit"}),
    "ReadMediaFile": ("read", _PATH),
    "Write": ("write", _PATH),
    "Edit": ("edit", _PATH),
    "Glob": ("search", {}), "Grep": ("search", {}),
    "FetchURL": ("fetch", {}),
    "Agent": ("subagent", {}), "AgentSwarm": ("subagent", {}),
    "TodoList": ("todo", {}),
    "Skill": ("skill", {}),
    "ExitPlanMode": ("plan", {}),
    "AskUserQuestion": ("ask_user", {}),
}


def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", ID)


def binary() -> str | None:
    """The pinned Kimi Code (installed by Harness), MAXXING_KIMI_BIN (tests), else None."""
    explicit = os.environ.get("MAXXING_KIMI_BIN")
    if explicit:
        return explicit
    b = home() / "npm" / "node_modules" / ".bin" / "kimi"
    return str(b) if b.exists() else None


def version() -> str | None:
    return helper.version_of(binary())


def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned Kimi Code (npm, no install scripts). It is a Node.js program: Node NODE_MIN at least."""
    have = helper.node_version(shutil.which("node"))
    if have < NODE_MIN:
        need = ".".join(map(str, NODE_MIN))
        return False, f"{LABEL} needs Node.js {need} or newer (found: {'.'.join(map(str, have)) or 'none'})"
    return helper.npm_install(sys.modules[__name__], f"{PACKAGE}@{version}", version)


def model_setting(cfg: dict) -> str:
    from maxxing import engines
    return engines.settings_of(cfg, ID)["model"] or DEFAULT_MODEL


def model_of(spec) -> str:
    """`provider/model` asked by Harness, else the engine's default model (Settings -> Engine)."""
    m = (spec.model or "").strip()
    if m and "/" in m:
        return m
    try:
        from maxxing import config
        return model_setting(config.load_config())
    except Exception:  # noqa: BLE001 - the helper must run even if the config cannot be read
        return DEFAULT_MODEL


def models(max_age_s: float = 3600) -> list[str]:
    """The chat's list: its vendor's models in the provider's catalogue (any other `provider/model` can be typed)."""
    return helper.vendor_models(DEFAULT_MODEL, VENDOR_MODELS, PROVIDERS, max_age_s)


def info(cfg: dict, keys: set[str]) -> dict:
    """Its state for the API: installed / pinned version, whether the provider of its model has its key."""
    from maxxing import providers
    installed = version()
    provider = model_setting(cfg).split("/", 1)[0]
    ok = providers.connected(cfg, provider)
    return {"installed": installed, "pinned": PIN,
            "needs": [n for n, missing in (("install", not installed), ("key", not ok)) if missing]}


def kimi_home(tid: str) -> Path:
    return home() / "homes" / helper.safe_name(tid)


def model_env(model: str, env: dict[str, str]) -> dict[str, str]:
    """The model of the turn, as Kimi reads one from its environment (nothing written to its config)."""
    from maxxing import providers
    pid, _, name = model.partition("/")
    p = providers.get(pid) or {}
    if not name or not p.get("openai"):
        return {}                            # not a model of a provider it accepts: Kimi says so itself
    kind = "kimi" if p.get("plan") else "openai"        # its own plan is spoken to as Kimi, any other API as OpenAI's
    return {"KIMI_MODEL_NAME": name, "KIMI_MODEL_PROVIDER_TYPE": kind, "KIMI_MODEL_BASE_URL": p["openai"],
            "KIMI_MODEL_API_KEY": env.get(p["env"], ""), "KIMI_MODEL_MAX_CONTEXT_SIZE": str(WINDOW)}


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: Kimi's environment, its home for this thread and its instructions file."""
    env = dict(os.environ)
    h = kimi_home(run.tid)
    h.mkdir(parents=True, exist_ok=True, mode=0o700)
    (h / "AGENTS.md").write_text(helper.instructions(run))
    env.update(KIMI_CODE_HOME=str(h), KIMI_DISABLE_TELEMETRY="1", KIMI_CODE_NO_AUTO_UPDATE="1",
               KIMI_CLI_NO_AUTO_UPDATE="1", KIMI_DISABLE_CRON="1")
    env.update(model_env(run.model, env))
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        shutil.rmtree(kimi_home(run.tid), ignore_errors=True)


class Turn(acp.Turn):
    """One user message run by `kimi acp`."""

    MODE = "yolo"                            # it asks nothing; a short internal call keeps its default mode (acp)
    TOOLS = TOOLS

    def argv(self, binary: str) -> list[str]:
        return [binary, "acp"]


class Driver(helper.HelperEngine):
    """Harness's walls apply what a Policy shapes, in Sandbox mode only (helper.HelperEngine.enforces)."""
    id, label = ID, LABEL


def main(argv: list[str]) -> int:
    return helper.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
