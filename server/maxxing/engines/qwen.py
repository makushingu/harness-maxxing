"""Qwen Code helper: runs a Harness turn with Alibaba's Qwen Code CLI.

    python -m maxxing.engines qwen           (Harness's helper protocol: engines/helper.py)

Qwen Code is driven over the Agent Client Protocol (`qwen --acp`, engines/acp.py). One run per message; the message,
the MCP servers and their secrets go on its stdin.

Its own: each Harness thread gets a Qwen home of its own (<state>/engines/qwen/homes/<thread>: QWEN_HOME), which holds
its sessions, its settings and the one file it reads its instructions from (AGENTS.md: the folder's CLAUDE.md, its
imports, the turn's instructions, the skills). Qwen Code would read a folder's CLAUDE.md, AGENTS.md and QWEN.md by
itself, all three at once: its settings name AGENTS.md only, so nothing is read twice. The model is given by
environment (OPENAI_*: nothing is written to a config file, the key included). Its mode is "yolo" (it asks nothing):
what a turn may do is Harness's walls in Sandbox mode (CAPS `rules: "sandbox"`). Switched off, because a run lasts one
message and the version is pinned: its self-update, its telemetry, its scheduler, and the memory it would write by
itself after each turn with model calls of its own (Harness's memory is the folder's).

It says the tokens of each model call, not dollars: the cost is an estimate at list prices (engines/pricelist.py).
Stdlib only.
"""
from __future__ import annotations

import json
import os
import shutil
import sys

from maxxing.engines import acp, contract, helper, pricelist

ID, LABEL = "qwen", "Qwen Code"
PROTOCOL = 2
PROVIDERS = ("openrouter", "alibaba", "alibaba-coding-plan")                 # key providers it accepts (providers.KEY_PROVIDERS)
CAPS: dict = {
    "vendor": "Alibaba", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True,
    "cost": "estimated", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": True,
    "agents": True, "oneshot": True, "via": [], "subagents": False, "ask_user": False, "voice": True,
}
BIN_ENV, BIN_PATH = "MAXXING_QWEN_BIN", "npm/node_modules/.bin/qwen"
FORWARDED_ENV = (BIN_ENV, "FAKE_QWEN_DIR")   # what the runner unit receives (the binary, the test double)
PIN = "0.29.1"                               # the Qwen Code version Harness was tested with
PACKAGE = "@qwen-code/qwen-code"
NODE_MIN = (22, 0, 0)                        # what that version asks of Node.js
ADAPTER_VERSION = "1"
COST_KIND = "estimated"
DEFAULT_MODEL = "openrouter/qwen/qwen3-coder-next"
VENDOR_MODELS = "openrouter/qwen/"           # its vendor's models in the catalogue (the chat's list)
WINDOW = 262_144
API_DOMAINS = ["openrouter.ai", "dashscope-intl.aliyuncs.com", "coding-intl.dashscope.aliyuncs.com"]
NOTE = ["Its cost is an estimate at list prices, from the tokens it reports.",
        "Its own scheduled tasks and the memory it writes by itself are off: use Harness's scheduled jobs and the "
        "folder's memory."]

# what Qwen Code is told once per thread home: nothing leaves, nothing updates, one instructions file, MCP tools
# listed to the model at once (its default hides them behind a search: extra model calls)
SETTINGS = {
    "general": {"enableAutoUpdate": False},
    "privacy": {"usageStatisticsEnabled": False},
    "telemetry": {"enabled": False},
    "memory": {"enableManagedAutoMemory": False, "enableManagedAutoDream": False},
    "context": {"fileName": ["AGENTS.md"]},
    "tools": {"toolSearch": {"enabled": False}},
}

# Qwen's tool -> (kind, {its input field: Harness's}); its fields already have Harness's names
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "run_shell_command": ("shell", {}),
    "read_file": ("read", {}),
    "write_file": ("write", {}),
    "edit": ("edit", {}),
    "notebook_edit": ("edit", {}),
    "grep_search": ("search", {}), "glob": ("search", {}), "list_directory": ("search", {}),
    "web_fetch": ("fetch", {}), "web_search": ("fetch", {}),
    "agent": ("subagent", {}),
    "todo_write": ("todo", {}),
    "skill": ("skill", {}),
    "exit_plan_mode": ("plan", {}),
    "ask_user_question": ("ask_user", {}),
}


def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned Qwen Code (npm, no install scripts). It is a Node.js program: Node NODE_MIN at least."""
    have = helper.node_version(shutil.which("node"))
    if have < NODE_MIN:
        need = ".".join(map(str, NODE_MIN))
        return False, f"{LABEL} needs Node.js {need} or newer (found: {'.'.join(map(str, have)) or 'none'})"
    return helper.npm_install(sys.modules[__name__], f"{PACKAGE}@{version}", version)


def model_env(model: str, env: dict[str, str]) -> dict[str, str]:
    """The model of the turn, as Qwen Code reads one from its environment (nothing written to its config)."""
    from maxxing import providers
    pid, _, name = model.partition("/")
    p = providers.get(pid) or {}
    if not name or not p.get("openai"):
        return {}                            # not a model of a provider it accepts: Qwen Code says so itself
    return {"OPENAI_API_KEY": env.get(p["env"], ""), "OPENAI_BASE_URL": p["openai"], "OPENAI_MODEL": name}


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: Qwen's environment, its home for this thread, its settings and its instructions file."""
    env = dict(os.environ)
    h = helper.thread_home(run)
    (h / "settings.json").write_text(json.dumps(SETTINGS))
    (h / "AGENTS.md").write_text(helper.instructions(run))
    for k in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "QWEN_MODEL"):
        env.pop(k, None)                     # only the turn's model, never one of the server's environment
    env.update(QWEN_HOME=str(h), QWEN_CODE_NO_RELAUNCH="1", QWEN_TELEMETRY_ENABLED="0",
               QWEN_USAGE_STATISTICS_ENABLED="0", QWEN_CODE_DISABLE_CRON="1")
    env.update(model_env(run.model, env))
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        helper.forget_home(run)


def priced(model: str) -> str:
    """The id its provider knows a model by (`openrouter/<id>` -> `<id>`, `alibaba/<id>` -> `<id>`)."""
    return pricelist.name(model)


class Turn(acp.Turn):
    """One user message run by `qwen --acp`."""

    MODE = "yolo"                            # it asks nothing; a short internal call keeps its asking mode (acp)
    TOOLS = TOOLS

    def argv(self, binary: str) -> list[str]:
        # a short internal call starts in the mode that asks (its default would be a model that judges each tool)
        return [binary, "--acp"] + ([] if self.allows() else ["--approval-mode", "default"])

    def name_of(self, up: dict) -> str:
        return str((up.get("_meta") or {}).get("toolName") or "")

    def question(self, msg: dict) -> bool:   # its question to the user comes as a permission, even in yolo
        return ((msg.get("params") or {}).get("_meta") or {}).get("qwenInteractionKind") == "user_question"

    def on(self, up: dict) -> None:
        u = (up.get("_meta") or {}).get("usage")
        if isinstance(u, dict) and up.get("sessionUpdate") == "agent_message_chunk":     # one model call ended
            cached = int(u.get("cachedReadTokens") or 0)
            self.tokens(contract.usage(max(int(u.get("inputTokens") or 0) - cached, 0), u.get("outputTokens"), cached))
        super().on(up)

    def price(self) -> float | None:
        return pricelist.cost_of(self.model, self.usage)


class Driver(helper.HelperEngine):
    """Harness's walls apply what a Policy shapes, in Sandbox mode only (helper.HelperEngine.enforces)."""
    id, label = ID, LABEL

    def estimate_cost(self, model: str, usage: dict) -> float:
        return pricelist.cost_of(model, usage)


helper.fill(globals())

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))             # noqa: F821 - given by helper.fill
