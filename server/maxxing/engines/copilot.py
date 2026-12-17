"""GitHub Copilot CLI helper: runs a Harness turn with GitHub's Copilot CLI.

    python -m maxxing.engines copilot           (Harness's helper protocol: engines/helper.py)

Copilot CLI is driven over the Agent Client Protocol (`copilot --acp`, engines/acp.py). One run per message; the message
and the MCP servers go on its stdin. Its model is reached with a key by environment ("bring your own key": OpenRouter's
OpenAI-compatible API), which needs no GitHub sign-in: nothing is written to a config file, the key included.

Its own: each Harness thread gets a home of its own (<state>/engines/copilot/homes/<thread>/copilot: COPILOT_HOME, its
sessions; the turn's HOME is not changed, so the tools it runs find the user's own settings, and it writes two small
identifier files there: .state/gh/device-id, .cache/Microsoft/DeveloperTools/deviceid), and one cache shared by all threads
(<state>/engines/copilot/cache: it unpacks about 330 MB on its first run). It reads the folder's CLAUDE.md, the files
that one imports and the folder's skills by itself, so the home's instructions file (copilot-instructions.md) holds only
what it would not read: the turn's own instructions and the MCP servers to reconnect. It asks nothing once its option
"allow all" is on (set before the message); its "autopilot" mode is never used (it loops on extra turns). What a turn may
do is Harness's walls in Sandbox mode (CAPS `rules: "sandbox"`). Switched off: its self-update, its telemetry, its
GitHub connections (offline mode: no GitHub sign-in, no GitHub tools, no web search or fetch) and its question form.

The server's environment may hold GitHub tokens for other work: the CLI would pick one up and try it, so every GITHUB*,
GH_* and COPILOT* variable that is not set here is removed.

It does not send the name of a tool: it is told from the tool's ACP kind and the fields of its input. It says the tokens
of the turn, not dollars: the cost is an estimate at list prices (engines/pricelist.py). A provider error (a wrong key,
an unknown model) comes as a notice, not as a protocol error: the notices of the CLI itself are the chunks of text that
carry no message id (the model's own text always has one). Stdlib only.
"""
from __future__ import annotations

import os
import sys

from maxxing.engines import acp, contract, helper, pricelist

ID, LABEL = "copilot", "GitHub Copilot CLI"
PROTOCOL = 2
PROVIDERS = ("openrouter", "github-copilot")                 # key providers it accepts (providers.KEY_PROVIDERS)
CAPS: dict = {
    "vendor": "GitHub", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "native", "skills": True, "mcp": True,
    "cost": "estimated", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": True,
    "agents": True, "oneshot": True, "via": [], "subagents": False, "ask_user": False, "voice": True,
}
BIN_ENV, BIN_PATH = "MAXXING_COPILOT_BIN", "npm/node_modules/.bin/copilot"
FORWARDED_ENV = (BIN_ENV, "FAKE_COPILOT_DIR")    # what the runner unit receives (the binary, the test double)
PIN = "1.0.118"                              # the Copilot CLI version Harness was tested with
PACKAGE = "@github/copilot"
NODE_MIN = (18, 0, 0)                        # its npm package is a small Node.js launcher of a native program
ADAPTER_VERSION = "1"
COST_KIND = "estimated"
DEFAULT_MODEL = "openrouter/openai/gpt-4.1-mini"
VENDOR_MODELS = "openrouter/openai/"         # the models of the vendor of its default model (the chat's list)
WINDOW = 128_000                             # what it assumes for a model it does not know
API_DOMAINS = ["openrouter.ai", "api.githubcopilot.com", "api.github.com", "github.com"]
NOTE = ["With an OpenRouter key it runs without a GitHub sign-in: GitHub's own tools, web search and web fetch are "
        "off, and its cost is an estimate at list prices. With the token of a GitHub Copilot plan it uses that "
        "plan's models and no cost is known.",
        "The first run unpacks about 330 MB, once for all conversations."]

# what must never reach it from the server's environment: anything that could sign it in, or point it elsewhere
FOREIGN = ("GITHUB", "GH_", "COPILOT")
OWN, TOKEN = "github-copilot", "COPILOT_GITHUB_TOKEN"     # its own plan (providers.KEY_PROVIDERS) and its token

# its tool (named by what its calls look like, see Turn.name_of) -> (kind, {its input field: Harness's})
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "bash": ("shell", {}),
    "view": ("read", {"path": "file_path"}),
    "create": ("write", {"path": "file_path", "file_text": "content"}),
    "edit": ("edit", {"path": "file_path", "old_str": "old_string", "new_str": "new_string"}),
    "grep": ("search", {}), "glob": ("search", {}),
    "sql": ("todo", {}),
}


def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned Copilot CLI (npm, no install scripts: its native program is an optional package)."""
    have = helper.node_version(helper.node())
    if have < NODE_MIN:
        need = ".".join(map(str, NODE_MIN))
        return False, f"{LABEL} needs Node.js {need} or newer (found: {'.'.join(map(str, have)) or 'none'})"
    return helper.npm_install(sys.modules[__name__], f"{PACKAGE}@{version}", version)


def model_env(model: str, env: dict[str, str]) -> dict[str, str]:
    """The model of the turn, as its "bring your own key" mode reads one from the environment."""
    from maxxing import providers
    pid, _, name = model.partition("/")
    p = providers.get(pid) or {}
    if name and pid == OWN:                  # its own plan: signed in by the token, GitHub's services reachable
        return {TOKEN: env.get(TOKEN, ""), "COPILOT_MODEL": name, "COPILOT_OFFLINE": ""}
    if not name or not p.get("openai"):
        return {}                            # not a model of a provider it accepts: it says so itself
    return {"COPILOT_PROVIDER_BASE_URL": p["openai"], "COPILOT_PROVIDER_API_KEY": env.get(p["env"], ""),
            "COPILOT_MODEL": name}


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: its environment, its home for this thread and the instructions it would not read itself."""
    # no variable of the server that names GitHub or Copilot: a token there would be tried as a sign-in
    env = {k: v for k, v in os.environ.items() if not k.startswith(FOREIGN)}
    h = helper.thread_home(run)
    cfg = h / "copilot"
    cfg.mkdir(exist_ok=True, mode=0o700)
    cache = run.eng.home() / "cache"
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    # the folder's CLAUDE.md, its imports and its skills are read by the CLI itself: only the rest goes here
    own = [x for x in (run.spec.instructions, run.spec.system) if x]
    if not run.spec.ephemeral:
        from maxxing.engines import mcp_bridge
        helper.servers_of(run)
        own.append(mcp_bridge.note(run.stale, LABEL))
    (cfg / "copilot-instructions.md").write_text("\n\n".join(x.strip() for x in own if x and x.strip()))
    env.update(COPILOT_HOME=str(cfg), COPILOT_CACHE_HOME=str(cache), COPILOT_OFFLINE="true",
               COPILOT_AUTO_UPDATE="false", COPILOT_TELEMETRY_DISABLED="true")
    got = model_env(run.model, dict(os.environ))
    env.update(got)
    for k in [k for k, v in got.items() if v == ""]:
        env.pop(k, None)
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind (the shared cache stays)
        helper.forget_home(run)


def priced(model: str) -> str:
    """The catalogue's id of a model (`openrouter/<id>` -> `<id>`)."""
    return model[len("openrouter/"):] if model.startswith("openrouter/") else model


class Turn(acp.Turn):
    """One user message run by `copilot --acp`."""

    TOOLS = TOOLS                            # no MODE: its "ask nothing" is an option, set in before_prompt

    def argv(self, binary: str) -> list[str]:
        out = [binary, "--acp", "--no-auto-update", "--disable-client-telemetry", "--disable-builtin-mcps",
               "--no-ask-user", "--secret-env-vars", f"COPILOT_PROVIDER_API_KEY,{TOKEN}"]
        return out

    def _open(self) -> None:
        """A short call is not in the folder: its session opens in an empty folder of its own home, so it reads none
        of the folder's instructions (its flag for that is not honoured over ACP) and has nothing to read or change."""
        if not self.spec.ephemeral:
            return super()._open()
        empty = helper.thread_home(self.run) / "empty"
        empty.mkdir(exist_ok=True)
        cwd, self.cwd = self.cwd, str(empty)
        try:
            super()._open()
        finally:
            self.cwd = cwd

    def feed(self) -> None:
        # a client that names itself is taken for a person at a terminal: say it is automation
        self._call("initialize", "initialize", {
            "protocolVersion": acp.PROTOCOL,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
                                   "_meta": {"github.com/copilot": {"interactive": False}}},
            "clientInfo": {"name": "harness", "version": ADAPTER_VERSION}})

    def before_prompt(self) -> list[tuple[str, dict]]:
        # "allow all" is an option of the session, kept with it; its "autopilot" mode loops on extra turns
        return [("session/set_config_option", {"configId": "allow_all", "value": "on"})] if self.allows() else []

    def name_of(self, up: dict) -> str:
        """It sends no tool name: its tools are told by the kind of the call and the fields of its input."""
        raw, kind, title = up.get("rawInput"), str(up.get("kind") or ""), str(up.get("title") or "")
        raw = raw if isinstance(raw, dict) else {}
        if kind == "other" and any(title.startswith(f"{s}-") for s in getattr(self, "mcp", None) or {}):
            return title                             # an MCP tool whose input has a `command` or a `query`
        if "command" in raw or kind == "execute":
            return "bash"
        if "file_text" in raw:
            return "create"
        if "old_str" in raw:
            return "edit"
        if "pattern" in raw:
            return "glob" if title.startswith("Finding files") or "paths" not in raw else "grep"
        if kind == "read" and "path" in raw:
            return "view"
        if "query" in raw and kind == "other":
            return "sql"
        return title if kind == "other" else ""      # an MCP tool: "<server>-<tool>", even without arguments

    def tool(self, name: str, acp_kind: str, raw: dict) -> tuple[str, dict, str]:
        for s in sorted(self.mcp, key=len, reverse=True):
            if name.startswith(f"{s}-"):
                return "mcp", dict(raw), s
        return super().tool(name, acp_kind, raw)

    def on(self, up: dict) -> None:
        text = acp._text(up.get("content")).strip() if up.get("sessionUpdate") == "agent_message_chunk" else ""
        if text.startswith(("Info:", "Error:")) and not up.get("messageId"):
            # a notice of the CLI itself ("Info: retrying", "Error: ..."): the model's words always carry a message id
            if text.startswith("Error:"):
                self._calls += 1             # nothing was answered: no figure to say
                self._fail(text[len("Error:"):].strip(), close=False)
            return
        out = up.get("rawOutput")
        if isinstance(out, dict) and isinstance(out.get("content"), str):
            up = {**up, "rawOutput": out["content"]}     # the text of the result, not its envelope with the diff
        super().on(up)

    def replied(self, res: dict) -> None:
        u = res.get("usage")
        if isinstance(u, dict):              # the turn's tokens; its input counts the cached ones
            cached = int(u.get("cachedReadTokens") or 0)
            self.total(contract.usage(max(int(u.get("inputTokens") or 0) - cached, 0), u.get("outputTokens"), cached,
                                      u.get("cachedWriteTokens")))

    def price(self) -> float | None:
        return pricelist.cost(priced(self.model), self.usage)


class Driver(helper.HelperEngine):
    """Harness's walls apply what a Policy shapes, in Sandbox mode only (helper.HelperEngine.enforces)."""
    id, label = ID, LABEL

    def estimate_cost(self, model: str, usage: dict) -> float:
        return pricelist.cost(priced(model), usage)


helper.fill(globals())

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))             # noqa: F821 - given by helper.fill
