"""Grok Build helper: runs a Harness turn with xAI's Grok Build CLI.

    python -m maxxing.engines grok           (Harness's helper protocol: engines/helper.py)

Grok Build is driven over the Agent Client Protocol (`grok agent stdio`, engines/acp.py). One run per message; the
message, the MCP servers and their secrets go on its stdin.

Its own: each Harness thread gets a Grok home of its own (<state>/engines/grok/homes/<thread>: GROK_HOME), which holds
its sessions and the one file it always reads its instructions from (AGENTS.md: the folder's CLAUDE.md, its imports,
the turn's instructions, the skills). The folder is left untrusted (its default): Grok Build then drops the folder's
own CLAUDE.md, AGENTS.md and skills, so nothing is read twice. The model is given by environment (XAI_API_KEY and the
base URLs of the provider: nothing is written to a config file, the key included). It has no mode that asks nothing:
the flag `--always-approve` (before `stdio`) does it, and what a turn may do is Harness's walls in Sandbox mode (CAPS
`rules: "sandbox"`). Switched off, because a run lasts one message and the version is pinned: its self-update, its
telemetry, its subagents, workflows, goals and memory, and what it would read of other agents' folders (~/.claude...).

It is a 200 MB program: npm brings it compressed (the package's `grok.br`), and it would decompress itself into each
thread's home on its first launch. The install decompresses it once, under the engine's own folder, and runs that one.

It says the tokens of each turn, not dollars: the cost is an estimate at list prices (engines/pricelist.py).
Stdlib only.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

from maxxing.engines import acp, contract, helper, pricelist

ID, LABEL = "grok", "Grok Build"
PROTOCOL = 2
PROVIDERS = ("openrouter", "xai")                 # key providers it accepts (providers.KEY_PROVIDERS)
CAPS: dict = {
    "vendor": "xAI", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True,
    "cost": "estimated", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": False,
    "agents": True, "oneshot": True, "via": [], "subagents": False, "ask_user": False, "voice": True,
}
BIN_ENV, BIN_PATH = "MAXXING_GROK_BIN", "bin/grok"
FORWARDED_ENV = (BIN_ENV, "FAKE_GROK_DIR")   # what the runner unit receives (the binary, the test double)
PIN = "1.0.97"                               # the Grok Build version Harness was tested with
PACKAGE = "@xai-official/grok"
NODE_MIN = (20, 0, 0)                        # what its npm package asks of Node.js (the program itself needs none)
ADAPTER_VERSION = "1"
COST_KIND = "estimated"
DEFAULT_MODEL = "openrouter/x-ai/grok-4.3"
VENDOR_MODELS = "openrouter/x-ai/"           # its vendor's models in the catalogue (the chat's list)
WINDOW = 256_000
API_DOMAINS = ["openrouter.ai", "api.x.ai"]
NOTE = ["Its cost is an estimate at list prices, from the tokens it reports.",
        "Its sub-agents, workflows and memory are off, its own scheduled tasks stop with the message (use Harness's "
        "scheduled jobs), and each new session sends about 15,000 tokens of its own instructions.",
        "It takes about 200 MB of disk once installed."]

# what Grok Build is told by environment: nothing leaves, nothing updates, nothing but the turn's model and the one
# instructions file is read (it would also look in ~/.claude, ~/.codex, ~/.cursor)
SWITCHES = {
    "GROK_DISABLE_AUTOUPDATER": "1", "GROK_TELEMETRY_ENABLED": "0", "GROK_TELEMETRY_MIXPANEL_ENABLED": "0",
    "GROK_TELEMETRY_TRACE_UPLOAD": "0", "GROK_ERROR_REPORTING": "0", "GROK_FEEDBACK_ENABLED": "0",
    "GROK_IMAGE_GEN": "0", "GROK_IMAGE_EDIT": "0", "GROK_SEND_FEEDBACK_TOOL": "0", "GROK_TITLE_REFRESH": "0",
    "GROK_SUBAGENTS": "0", "GROK_WORKFLOWS": "0", "GROK_GOAL": "0", "GROK_MEMORY": "0",
    **{f"GROK_{o}_{w}_ENABLED": "0" for o in ("CLAUDE", "CODEX", "CURSOR")
       for w in ("SKILLS", "RULES", "AGENTS", "MCPS", "HOOKS", "SESSIONS")},
}

# Grok's tool (its model-facing name, `_meta["x.ai/tool"].name`) -> (kind, {its input field: Harness's})
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "run_terminal_command": ("shell", {}),
    "get_command_or_subagent_output": ("shell", {}), "kill_command_or_subagent": ("shell", {}),
    "monitor": ("shell", {}),
    "read_file": ("read", {"target_file": "file_path"}),
    "write": ("write", {}),
    "search_replace": ("edit", {}),
    "grep": ("search", {}), "list_dir": ("search", {"target_directory": "path"}),
    "web_search": ("web_search", {}),
    "spawn_subagent": ("subagent", {}),
    "todo_write": ("todo", {}),
    "enter_plan_mode": ("plan", {}), "exit_plan_mode": ("plan", {}),
    "ask_user_question": ("ask_user", {}),
}

_installing = False                          # during install the npm wrapper counts as "the binary" (npm_install checks)


def binary() -> str | None:
    """MAXXING_GROK_BIN, else the program the install decompressed (never npm's launcher: it would unpack another
    copy into whatever home it runs with)."""
    explicit = os.environ.get(BIN_ENV)
    if explicit:
        return explicit
    b = home() / BIN_PATH                    # noqa: F821 - given by helper.fill
    if b.is_file():
        return str(b)
    w = home() / "npm" / "node_modules" / ".bin" / "grok"    # noqa: F821
    return str(w) if _installing and w.exists() else None


def version() -> str | None:
    """`grok --version` run in a throw-away home: it writes its docs and logs into its home even for that."""
    b = binary()
    if not b:
        return None
    with tempfile.TemporaryDirectory(prefix="grok-v-") as d:
        # its own environment: the server's is shared by the threads that ask for versions at the same time
        return helper.version_of(b, env={**os.environ, "GROK_HOME": d, "HOME": d})


UNPACK = ("const z=require('zlib'),f=require('fs');"
          "f.writeFileSync(process.argv[2],z.brotliDecompressSync(f.readFileSync(process.argv[1])),{mode:0o755})")


def install(version_: str = PIN) -> tuple[bool, str]:
    """Install the pinned Grok Build: npm (no install scripts) brings it compressed; it is decompressed once, here."""
    global _installing
    node = helper.node()
    have = helper.node_version(node)
    if have < NODE_MIN:
        need = ".".join(map(str, NODE_MIN))
        return False, f"{LABEL} needs Node.js {need} or newer to download it (found: {'.'.join(map(str, have)) or 'none'})"
    system, arch = helper.machine()
    if system == "win32":
        return False, f"{LABEL} is not supported on Windows yet"
    _installing = True
    try:
        ok, msg = helper.npm_install(sys.modules[__name__], f"{PACKAGE}@{version_}", version_)
    finally:
        _installing = False
    if not ok:
        return False, msg
    pkg = home() / "npm" / "node_modules" / "@xai-official" / f"grok-{system}-{arch}" / "bin"    # noqa: F821
    br = pkg / "grok.br"
    if not br.is_file():
        return False, f"{LABEL}: the package for {system}-{arch} was not installed (npm skipped it)"
    out = home() / BIN_PATH                  # noqa: F821
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        p = subprocess.run([node, "-e", UNPACK, str(br), str(tmp)], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:      # a slow machine: past 300 s
        tmp.unlink(missing_ok=True)
        return False, f"could not decompress the Grok Build program: {e}"[-800:]
    if p.returncode or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        return False, (p.stderr or "could not decompress the Grok Build program").strip()[-800:]
    tmp.chmod(0o755)
    os.replace(tmp, out)
    shutil.rmtree(home() / "npm", ignore_errors=True)        # noqa: F821 - the compressed copy: 58 MB less
    got = version()
    return (True, got or version_) if got else (False, "the decompressed program does not start")


def model_env(model: str, env: dict[str, str]) -> dict[str, str]:
    """The model of the turn, as Grok Build reads one from its environment (nothing written to its config)."""
    from maxxing import providers
    pid, _, name = model.partition("/")
    p = providers.get(pid) or {}
    if not name or not p.get("openai"):
        return {}                            # not a model of a provider it accepts: Grok Build says so itself
    # its key variable keeps xAI's name; the base URLs send both the calls and the model list to the provider
    return {"XAI_API_KEY": env.get(p["env"], ""), "GROK_XAI_API_BASE_URL": p["openai"],
            "GROK_MODELS_BASE_URL": p["openai"], "GROK_DEFAULT_MODEL": name}


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: Grok's environment, its home for this thread and its instructions file."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GROK_", "XAI_"))}   # nothing of the server's
    h = helper.thread_home(run)
    (h / "AGENTS.md").write_text(helper.instructions(run))
    env.update(GROK_HOME=str(h), **SWITCHES)
    env.update(model_env(run.model, dict(os.environ)))
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        return helper.forget_home(run)
    # its log (no switch turns it off) records the last characters of the key: not kept after the run
    shutil.rmtree(helper.thread_home(run) / "logs", ignore_errors=True)


def priced(model: str) -> str:
    """The id its provider knows a model by (`openrouter/<id>` -> `<id>`, `xai/<id>` -> `<id>`)."""
    return pricelist.name(model)


class Turn(acp.Turn):
    """One user message run by `grok agent stdio`."""

    TOOLS = TOOLS
    # an unknown session AND another folder than the session's both say this; the code is checked in `_reply`
    LOST = re.compile(r"^\s*path not found\.?\s*$", re.I)

    def argv(self, binary: str) -> list[str]:
        # it has no mode that asks nothing: its flag does (before `stdio`); a short internal call keeps its asking
        return [binary, "agent"] + (["--always-approve"] if self.allows() else []) + ["--no-leader", "stdio"]

    def _reply(self, what: str, msg: dict) -> None:
        err, res = msg.get("error"), msg.get("result") or {}
        if what == "session" and isinstance(err, dict) and not self._missing(err):
            # "Path not found." for another reason than a missing session file is an error like any other
            msg = {**msg, "error": {**err, "message": f"{err.get('message') or 'error'} (code {err.get('code')})"}}
        elif what in ("prompt", "session") and isinstance(err, dict) and isinstance(err.get("data"), dict):
            # its JSON-RPC message is "Internal error": what the provider said (a 401, an unknown model) is in data
            said = str(err["data"].get("message") or "").split("\n\n")[0].strip()
            if said and not (what == "session" and self.LOST.search(str(err.get("message") or ""))):
                msg = {**msg, "error": {**err, "message": said[:600]}}
        elif what == "session" and not err:
            if self._wrong_model(res):
                return
        elif what == "before session/set_model" and err:
            # the answer would come from the session's old model (and be priced as the new one)
            return self._fail(f"{LABEL} refused to switch to the model {priced(self.model)}: "
                              f"{str((err or {}).get('message') or 'error')[:200]}")
        super()._reply(what, msg)

    def _wrong_model(self, res: dict) -> bool:
        """An unknown model is not an error for it: it quietly answers with another (the first of its list).
        Said here instead, before the message is sent; a known model other than the session's is selected."""
        want = priced(self.model)
        state = res.get("models") or (res.get("_meta") or {}).get("modelState") or {}
        have = {str(m.get("modelId")) for m in state.get("availableModels") or [] if isinstance(m, dict)}
        if not want or not state.get("currentModelId") or state["currentModelId"] == want:
            return False
        if want not in have:
            self._fail(f"{LABEL} has no model {want} (check the model id in Settings -> Engines)")
            return True
        self._switch = [("session/set_model", {"modelId": want})]
        return False

    _switch: list[tuple[str, dict]] = []

    def before_prompt(self) -> list[tuple[str, dict]]:
        return self._switch

    @staticmethod
    def _missing(err: dict) -> bool:
        data = err.get("data")
        return not isinstance(data, dict) or data.get("code") in (None, "FS_NOT_FOUND")

    def name_of(self, up: dict) -> str:
        name = str(((up.get("_meta") or {}).get("x.ai/tool") or {}).get("name") or "")
        raw = up.get("rawInput")
        if name == "use_tool" and isinstance(raw, dict) and raw.get("tool_name"):
            return f"mcp__{raw['tool_name']}"    # its MCP tools come as use_tool("<server>__<tool>", input)
        return name

    def tool(self, name: str, acp_kind: str, raw: dict) -> tuple[str, dict, str]:
        if name.startswith("mcp__"):
            server = next((s for s in sorted(self.mcp, key=len, reverse=True) if name.startswith(f"mcp__{s}__")),
                          name[5:].split("__", 1)[0])
            inp = raw.get("tool_input")
            return "mcp", dict(inp) if isinstance(inp, dict) else {}, server
        if name == "search_tool":                # it looks for MCP tools to use: not a search of the folder
            return "other", dict(raw), ""
        return super().tool(name, acp_kind, raw)

    def replied(self, res: dict) -> None:
        """The turn's tokens, said in the prompt's reply (it sends no usage_update and no cost)."""
        meta = res.get("_meta") or {}
        u = meta.get("usage") if isinstance(meta.get("usage"), dict) else meta
        cached = int(u.get("cachedReadTokens") or 0)
        if meta.get("modelId"):
            self.real_model = f"{self.model.partition('/')[0]}/{meta['modelId']}"
        self.total(contract.usage(max(int(u.get("inputTokens") or 0) - cached, 0), u.get("outputTokens"), cached))

    def price(self) -> float | None:
        return pricelist.cost_of(self.real_model or self.model, self.usage)


class Driver(helper.HelperEngine):
    """Harness's walls apply what a Policy shapes, in Sandbox mode only (helper.HelperEngine.enforces)."""
    id, label = ID, LABEL

    def estimate_cost(self, model: str, usage: dict) -> float:
        return pricelist.cost_of(model, usage)


helper.fill(globals())

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))             # noqa: F821 - given by helper.fill
