"""Mistral Vibe helper: runs a Harness turn with Mistral AI's coding CLI.

    python -m maxxing.engines vibe           (Harness's helper protocol: engines/helper.py)

Mistral Vibe is driven over the Agent Client Protocol (`vibe-acp`, engines/acp.py). One run per message; the message,
the MCP servers and their secrets go on its stdin. It is a Python program (PyPI `mistral-vibe`, Python 3.12 or newer):
it is installed in a virtualenv of its own under the engine's home.

Its own: each Harness thread gets a Vibe home of its own (<state>/engines/vibe/homes/<thread>: VIBE_HOME), which holds
its sessions and the one file it reads its instructions from (AGENTS.md: the folder's CLAUDE.md, its imports, the
turn's instructions, the skills; Vibe reads a folder's own AGENTS.md only in a folder it trusts, and none is trusted,
so nothing is read twice). Its configuration is given by environment, nothing is written to a config file, the key
included: the provider names the variable that holds the key (OpenRouter's), the model and its list prices are the
turn's. Its mode is "auto-approve" (it asks nothing): what a turn may do is Harness's walls in Sandbox mode (CAPS
`rules: "sandbox"`). Switched off, because a run lasts one message and the version is pinned: its telemetry, its
update checks, its model catalogue, its notifications, its connectors, its sub-agents, its background processes and
its pull request monitor.

It says a turn's tokens, and a cumulative cost computed from the prices it was given: the cost is an estimate at list
prices, computed here from the turn's tokens (engines/pricelist.py), never read from its running total.
Stdlib only.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from maxxing.engines import acp, contract, helper, pricelist

ID, LABEL = "vibe", "Mistral Vibe"
PROTOCOL = 2
PROVIDERS = ("openrouter", "mistral")                 # key providers it accepts (providers.KEY_PROVIDERS)
CAPS: dict = {
    "vendor": "Mistral AI", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True,
    "cost": "estimated", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": False,
    "agents": True, "oneshot": True, "via": [], "subagents": False, "ask_user": False, "voice": True,
}
BIN_ENV, BIN_PATH = "MAXXING_VIBE_BIN", "venv/bin/vibe-acp"
FORWARDED_ENV = (BIN_ENV, "FAKE_VIBE_DIR")   # what the runner unit receives (the binary, the test double)
PIN = "3.2.0"                                # the Mistral Vibe version Harness was tested with
PACKAGE = "mistral-vibe"
PYTHON_MIN = (3, 12)                         # what that version asks of Python (a GIL build)
ADAPTER_VERSION = "1"
COST_KIND = "estimated"
DEFAULT_MODEL = "openrouter/mistralai/devstral-2512"
VENDOR_MODELS = "openrouter/mistralai/"      # its vendor's models in the catalogue (the chat's list)
WINDOW = 262_144
API_DOMAINS = ["openrouter.ai", "api.mistral.ai"]
NOTE = ["Its cost is an estimate at list prices, from the tokens it reports.",
        "Its sub-agents, background processes and connectors are off, and it lists MCP tools to the model through "
        "extra calls (more tokens on a turn that uses them).",
        "The first install downloads about 450 MB (a Python environment of its own)."]

# what Vibe is told by environment (its settings, `VIBE_<KEY>`): nothing leaves, nothing updates, nothing runs beside
# the turn
SWITCHES = {
    "VIBE_ENABLE_TELEMETRY": "false", "VIBE_ENABLE_OTEL": "false", "VIBE_ENABLE_UPDATE_CHECKS": "false",
    "VIBE_ENABLE_AUTO_UPDATE": "false", "VIBE_ENABLE_NOTIFICATIONS": "false", "VIBE_ENABLE_MODEL_CATALOG": "false",
    "VIBE_ENABLE_BUILTIN_MODELS": "false", "VIBE_ENABLE_CONNECTORS": "false", "VIBE_ENABLE_PR_MONITORING": "false",
    "VIBE_ENABLE_SUBAGENTS": "false", "VIBE_ENABLE_BACKGROUND_PROCESSES": "false",
}
ALIAS = "run"                                # the one model entry of a turn

# Vibe's tool (`_meta.tool_name`) -> (kind, {its input field: Harness's})
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "bash": ("shell", {}),
    "read_file": ("read", {"filePath": "file_path"}),
    "write_file": ("write", {"filePath": "file_path"}),
    "edit": ("edit", {"filePath": "file_path", "oldString": "old_string", "newString": "new_string",
                      "replaceAll": "replace_all"}),
    "grep": ("search", {}),
    "web_fetch": ("fetch", {}), "web_search": ("web_search", {}),
    "task": ("subagent", {}),
    "todo": ("todo", {}),
    "skill": ("skill", {}),
    "ask_user_question": ("ask_user", {}),
}


def _python() -> str | None:
    """A system Python of PYTHON_MIN or newer (when `uv` is not there to fetch one)."""
    for name in ("python3.14", "python3.13", "python3.12", "python3"):
        exe = shutil.which(name)
        if not exe:
            continue
        try:
            out = subprocess.run([exe, "-c", "import sys;print(*sys.version_info[:2])"], capture_output=True,
                                 text=True, timeout=30).stdout.split()
        except (OSError, subprocess.SubprocessError):
            continue
        if len(out) == 2 and tuple(map(int, out)) >= PYTHON_MIN:
            return exe
    return None


def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned Mistral Vibe in a virtualenv of its own (wheels only, no build scripts): with `uv` when it
    is there, else with the system Python when it is 3.12 or newer. The installed one is put back when it fails
    (moved aside, not built elsewhere: a virtualenv's scripts name its own path)."""
    venv = home() / "venv"
    old = venv.with_name("venv.old")
    home().mkdir(parents=True, exist_ok=True)
    shutil.rmtree(old, ignore_errors=True)
    if venv.exists():
        os.replace(venv, old)
    ok, msg = _build(venv, version)
    if ok:
        shutil.rmtree(old, ignore_errors=True)
    elif old.exists():
        shutil.rmtree(venv, ignore_errors=True)
        os.replace(old, venv)
    return ok, msg


def _build(venv: Path, version: str) -> tuple[bool, str]:
    spec, need = f"{PACKAGE}=={version}", ".".join(map(str, PYTHON_MIN))
    uv = shutil.which("uv")
    if uv:
        steps = [[uv, "venv", "--python", need, str(venv)],
                 [uv, "pip", "install", "--python", str(venv / "bin" / "python"), "--only-binary", ":all:", spec]]
    else:
        py = _python()
        if not py:
            return False, f"{LABEL} needs Python {need} or newer, or `uv` to fetch one: neither was found"
        steps = [[py, "-m", "venv", str(venv)],
                 [str(venv / "bin" / "python"), "-m", "pip", "install", "--only-binary", ":all:", spec]]
    for argv in steps:
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=1800)
        except (OSError, subprocess.SubprocessError) as e:
            return False, f"{LABEL}: {e}"[:800]
        if p.returncode:
            return False, (p.stderr or p.stdout or "install failed").strip()[-800:]
    if not binary():
        return False, f"{LABEL} installed, but {BIN_PATH} is missing"
    return True, version


def model_env(model: str, env: dict[str, str]) -> dict[str, str]:
    """The provider and the model of the turn, as Vibe reads them from its environment (a provider of the catalogue
    with its own key variable: the key itself is not repeated here), with the model's list prices so that what it
    says of its cost is the same estimate as ours."""
    from maxxing import providers
    pid, _, name = model.partition("/")
    p = providers.get(pid) or {}
    if not name or not p.get("openai") or not p.get("env"):
        return {}                            # not a model of a provider it accepts: Vibe says so itself
    price = pricelist.price_of(model)
    entry = {"name": name, "provider": pid, "alias": ALIAS, "max_context_length": WINDOW,
             "input_price": round(price.get("prompt", 0.0) * 1e6, 6),
             "output_price": round(price.get("completion", 0.0) * 1e6, 6)}
    if price.get("cache_read"):
        entry["cached_input_price"] = round(price["cache_read"] * 1e6, 6)
    provider = {"name": pid, "api_base": p["openai"], "api_key_env_var": p["env"], "backend": "generic",
                "reasoning_field_name": "reasoning"}          # without it a model's thoughts are not read
    return {"VIBE_PROVIDERS": json.dumps([provider]), "VIBE_MODELS": json.dumps([entry]), "VIBE_ACTIVE_MODEL": ALIAS}


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: Vibe's environment, its home for this thread and its instructions file."""
    from maxxing import providers
    env = dict(os.environ)
    h = helper.thread_home(run)
    (h / "AGENTS.md").write_text(helper.instructions(run))
    mine = (providers.get(run.model.partition("/")[0]) or {}).get("env")
    for k in [k for k in env if k.startswith("VIBE_")] + ["MISTRAL_API_KEY"]:
        if k != mine:                        # only the turn's model and its key, never the server's own settings
            env.pop(k, None)
    env.update(SWITCHES)
    env["VIBE_HOME"] = str(h)
    if run.spec.only_kinds is not None:      # a short internal call starts in the mode that asks (and is refused)
        env["VIBE_DEFAULT_APPROVAL_POLICY"] = "ask"
    env.update(model_env(run.model, env))
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        helper.forget_home(run)


def priced(model: str) -> str:
    """The id its provider knows a model by (`openrouter/<id>` -> `<id>`, `mistral/<id>` -> `<id>`)."""
    return pricelist.name(model)


class Turn(acp.Turn):
    """One user message run by `vibe-acp`."""

    MODE = "auto-approve"                    # it asks nothing; a short internal call keeps its asking mode (acp)
    TOOLS = TOOLS

    def argv(self, binary: str) -> list[str]:
        return [binary]

    def name_of(self, up: dict) -> str:
        return str((up.get("_meta") or {}).get("tool_name") or "")

    def tool(self, name: str, acp_kind: str, raw: dict) -> tuple[str, dict, str]:
        """Its MCP tools are named `mcp_<server>.<tool>`; its file paths may be relative to the folder."""
        for s in sorted(self.mcp, key=len, reverse=True):
            if name.startswith(f"mcp_{s}."):
                return "mcp", dict(raw), s
        if name == "search_tool_functions":      # it looks for MCP tools to use: not a search of the folder
            return "other", dict(raw), ""
        kind, inp, srv = super().tool(name, acp_kind, raw)
        p = inp.get("file_path")
        if isinstance(p, str) and p and not os.path.isabs(p):       # it names a file from its folder: Changes needs the path
            inp["file_path"] = os.path.normpath(os.path.join(self.cwd, p))
        return kind, inp, srv

    def replied(self, res: dict) -> None:
        """What the turn used, said in the prompt's reply (its running totals in `usage_update` span resumed
        sessions: not read)."""
        u = res.get("usage")
        if isinstance(u, dict):
            cached = int(u.get("cachedReadTokens") or 0)
            self.total(contract.usage(max(int(u.get("inputTokens") or 0) - cached, 0), u.get("outputTokens"), cached))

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
