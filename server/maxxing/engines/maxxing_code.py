"""Maxxing Code helper: runs a Harness turn with Maxxing Code, the open source coding agent of Harness's maintainers.

    python -m maxxing.engines maxxing-code      (Harness's helper protocol: engines/helper.py)

Maxxing Code is driven over the Agent Client Protocol (`maxxing-code acp`, engines/acp.py). One run per message; the
message, the MCP servers and their secrets go on its stdin. The model, the permission mode and the effort are chosen
when the session opens (`_meta["maxxing-code"]` of session/new and session/load): nothing on a command line.

At the level of Claude Code in Harness (CAPS), through ACP:
  - pictures attached to the message go as image blocks (acp.Turn.pictures);
  - a message written during the turn is a prompt it reads before its next model call (inject);
  - Harness's modes are its own (default, accept-edits, plan, bypass; bypass inside Harness's walls); what it asks
    before a tool goes to Harness's approvals (mode Ask, an agent's approvals: acp.Turn._ask), and is refused when
    nobody can answer;
  - its question to the user (options `answer-<n>`) is asked the same way: the user names the answer in the reason
    of a Deny; without approvals it decides by itself;
  - in plan mode its "Ready to code?" (kind switch_mode) ends the turn with the plan as the answer: the user
    validates it in Harness, the next message runs in the session's mode;
  - the topic's agents (TurnSpec.subagents) are its sub-agent types (<home>/agents/<name>.md, `agent_files`);
  - a side question (TurnSpec.fork) runs in a home of its own holding a copy of the thread's sessions, where the
    session is forked (session/fork) and asked in plan mode; that home is removed after: the thread is never written.

Its own: each Harness thread gets a Maxxing Code home of its own (<state>/engines/maxxing-code/homes/<thread>:
MAXXING_CODE_HOME), never the user's ~/.maxxing-code. It holds the thread's sessions and two files Harness writes
before each message:
  - settings.json: the turn's deny rules (Harness's policy and an agent's forbidden tools, in the rule syntax Maxxing
    Code shares with Claude Code; it applies them in every mode, bypass included: CAPS `rules: "native"`), its allow
    rules (the turn's pre-allowed tools, a topic's "Always allow"; none in plan mode), and the
    session's folder in `trustedFolders`, so the folder's own tools (`.maxxing/tools/`) are loaded - except when a
    rule forbids the shell (a folder's tool runs a command that no shell rule would see);
  - MAXXING.md: what it would not read by itself (the turn's own instructions, the MCP servers to reconnect). It reads
    the folder's CLAUDE.md, the files it imports, every level above and `.claude/skills` natively (`memory: native`);
    Harness's own skills folder is linked into its home when it is not ~/.claude.

It reports the tokens and the dollars of each model call (`_meta["maxxing-code"]` of usage_update) and the total of
the turn (the prompt's reply): COST_KIND "reported". Installed by its own script (a single binary in ~/.local/bin),
updated by `maxxing-code update`. Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from maxxing.engines import acp, contract, helper
from maxxing.engines import rules as R

ID, LABEL = "maxxing-code", "Maxxing Code"
PROTOCOL = 2
# key providers it accepts (providers.KEY_PROVIDERS): every API key it can use and Harness lists
PROVIDERS = ("openrouter", "anthropic", "openai", "gemini", "mistral", "xai", "alibaba", "moonshotai", "deepseek",
             "kimi-code-plan-global", "alibaba-coding-plan", "groq", "cerebras", "togetherai", "fireworks-ai",
             "deepinfra", "nvidia", "zai", "zai-coding-plan", "minimax", "minimax-coding-plan", "opencode", "opencode-go")
CAPS: dict = {
    "vendor": "open source (MIT)", "status": "beta", "rules": "native", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": True, "aside": True, "plan_mode": True, "approvals": True,
    "modes": ["bypass", "acceptEdits", "default", "plan", "sandbox", "ask"], "sandbox": "harness", "memory": "native",
    "skills": True, "mcp": True, "cost": "reported", "quotas": False, "effort": ["low", "medium", "high", "max"],
    "models": "provider", "images": True, "thinking": True, "agents": True, "oneshot": True, "via": [],
    "subagents": True, "ask_user": True, "voice": True,
}
BIN_ENV = "MAXXING_CODE_BIN"
FORWARDED_ENV = (BIN_ENV, "FAKE_MXCODE_DIR")  # what the runner unit receives (the binary, the test double)
PIN = "0.6.0"                                # the Maxxing Code version Harness was tested with (the oldest it takes)
FORKS = True                                 # a side question runs on a copy of the thread (session/fork)
FORK_SINCE = "0.6.0"                         # the first version with session/fork
INSTALL_URL = "https://maxxing-code.com/install"
ADAPTER_VERSION = "1"
COST_KIND = "reported"
DEFAULT_MODEL = "openrouter/nvidia/nemotron-3.5-lightning:free"
WINDOW = 128_000                             # when it does not say (it does: usage_update `size`)
# Harness's provider id -> Maxxing Code's (the models.dev ids), where they differ
PROVIDER_IDS = {"gemini": "google"}
API_DOMAINS = ["openrouter.ai", "api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com",
               "api.mistral.ai", "api.x.ai", "dashscope-intl.aliyuncs.com", "coding-intl.dashscope.aliyuncs.com",
               "api.moonshot.ai", "api.deepseek.com", "api.kimi.ai", "api.groq.com", "api.cerebras.ai",
               "api.together.xyz", "api.fireworks.ai", "api.deepinfra.com", "integrate.api.nvidia.com", "api.z.ai",
               "api.minimax.io", "opencode.ai", "models.dev"]
NOTE = ["Harness's deny rules are written to its settings and applied by it in every mode; an agent's own rules "
        "(checked before each tool call) are refused.",
        "It is updated by `maxxing-code update` on the server, not by Harness."]

# Maxxing Code's tool -> (kind, {its input field: Harness's}); its fields already have Harness's names
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "bash": ("shell", {}),
    "read": ("read", {}),
    "write": ("write", {}),
    "edit": ("edit", {}),
    "grep": ("search", {}), "glob": ("search", {}),
    "web_fetch": ("fetch", {}), "web_search": ("web_search", {}),
    "task": ("subagent", {}),
    "todo": ("todo", {}),
    "skill": ("skill", {}),
    "exit_plan": ("plan", {}),
    "ask_user": ("ask_user", {}),
}
# Harness's permission modes (TurnSpec.mode) -> its own
MODES = {"bypass": "bypass", "acceptEdits": "accept-edits", "default": "default", "plan": "plan"}
EFFORTS = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "max"}
# Harness's tool kinds -> its tool names (a sub-agent's tool list: `tools` of agents/<name>.md)
KIND_TOOLS = {"shell": ["bash"], "read": ["read"], "write": ["write"], "edit": ["edit"], "search": ["grep", "glob"],
              "fetch": ["web_fetch"], "web_search": ["web_search"], "todo": ["todo"], "skill": ["skill"]}
# Harness's rule kinds -> the rule names Maxxing Code applies (its permission families: docs/permissions.md)
RULE_NAMES = {"shell": "Bash", "read": "Read", "write": "Edit", "edit": "Edit", "fetch": "WebFetch",
              "web_search": "WebSearch", "subagent": "Task"}
# a native rule (Claude Code's words) it reads as written: the names it knows, aliases included
NATIVE_NAMES = {"Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "WebFetch", "WebSearch", "Task", "Agent"}


def binary() -> str | None:
    """MAXXING_CODE_BIN (tests), else the one its install script puts in ~/.local/bin, else one on the PATH."""
    explicit = os.environ.get(BIN_ENV)
    if explicit:
        return explicit
    local = Path.home() / ".local" / "bin" / "maxxing-code"
    if local.is_file():
        return str(local)
    return shutil.which("maxxing-code")


def _ver(v: str | None) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def install(version: str = "") -> tuple[bool, str]:
    """Its own install script (a checked single binary into ~/.local/bin): the latest version, or `version`."""
    try:
        with urllib.request.urlopen(urllib.request.Request(INSTALL_URL, headers={"User-Agent": "harness"}),
                                    timeout=30) as r:
            script = r.read()
    except Exception as e:  # noqa: BLE001 - said to the user
        return False, f"its install script could not be downloaded ({e})"[:400]
    env = {k: v for k, v in os.environ.items() if k not in ("VERSION", "MAXXING_CODE_INSTALL_DIR")}
    if version:
        env["VERSION"] = version
    with tempfile.NamedTemporaryFile("wb", suffix=".sh", delete=False) as f:
        f.write(script)
    try:
        p = subprocess.run(["sh", f.name], capture_output=True, text=True, timeout=900, env=env,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"its install script failed ({e})"[:400]
    finally:
        os.unlink(f.name)
    got = version_of_binary()
    if p.returncode != 0 or not got:
        return False, (p.stderr or p.stdout or "its install script failed").strip()[-800:]
    return True, got


def version_of_binary() -> str | None:
    return helper.version_of(binary())


def info(cfg: dict, keys: set[str]) -> dict:
    """Installed version; `pinned` is the version it was tested with until a newer one is installed (it updates
    itself: `maxxing-code update`), so Install is offered only when it is missing or older."""
    from maxxing import providers
    installed = version_of_binary()
    ok = providers.connected(cfg, model_setting(cfg).split("/", 1)[0])
    pinned = installed if installed and _ver(installed) >= _ver(PIN) else PIN
    return {"installed": installed, "pinned": pinned,
            "needs": [n for n, missing in (("install", not installed), ("key", not ok)) if missing]}


def models(max_age_s: float = 3600) -> list[str]:
    """The chat's list: its default model, then the catalogue of every provider it accepts that has a key."""
    from maxxing import config, providers
    try:
        cfg = config.load_config()
    except Exception:  # noqa: BLE001
        cfg = {}
    out = [DEFAULT_MODEL]
    for pid in PROVIDERS:
        if providers.connected(cfg, pid):
            out += [m["id"] for m in providers.catalog(pid, max_age_s) if m["id"] not in out]
    return out


def cli_model(model: str) -> str:
    """Harness's `provider/model` as Maxxing Code names it (`gemini/x` -> `google/x`)."""
    pid, _, rest = model.partition("/")
    return f"{PROVIDER_IDS.get(pid, pid)}/{rest}" if rest else model


def native_rules(rule: str) -> list[str] | None:
    """A Harness tool rule in Maxxing Code's words; None when it has no rule for it (the turn is refused)."""
    kind, arg, native = R.parse(rule)
    if not kind:
        return None
    if kind == "mcp":
        srv, _, tool = arg.partition("/")
        return [f"mcp__{srv}__{tool}" if tool else f"mcp__{srv}"] if srv else None
    if native:
        name = str(rule).strip().split("(", 1)[0]
        if name not in NATIVE_NAMES:
            return None
        return [str(rule).strip().replace("Agent", "Task", 1) if name == "Agent" else str(rule).strip()]
    name = RULE_NAMES.get(kind)
    if not name:
        return None
    if kind in ("read", "write", "edit") and arg.startswith("/"):
        arg = "/" + arg                      # absolute in its syntax (`//etc/x`); `/x` would be the project's
    return [f"{name}({arg})" if arg else name]


def _natives(rules: list) -> list[str]:
    out: list[str] = []
    for r in rules:
        for x in native_rules(str(r)) or []:
            if x not in out:
                out.append(x)
    return out


def settings_of(spec) -> dict:
    """The settings.json Harness writes into the thread's home before a message: the deny rules, and what passes
    without asking (the turn's pre-allowed tools, a topic's "Always allow"; a rule it cannot write still asks). A
    plan-mode turn gets no allow rule: they come before its mode, which refuses every change."""
    out: dict = {"permissions": {"deny": _natives([*spec.tools_off, *spec.policy.deny])}}
    allow = [] if spec.mode == "plan" else _natives([*spec.tools_free, *spec.policy.allow])
    if allow:
        out["permissions"]["allow"] = allow
    shell_ruled = any(R.parse(str(r))[0] == "shell" for r in [*spec.tools_off, *spec.policy.deny])
    if not spec.ephemeral and not shell_ruled:
        out["trustedFolders"] = [str(Path(spec.cwd).resolve())]
    return out


def _line(v) -> str:
    return " ".join(str(v or "").split())


def agent_files(spec) -> dict[str, str]:
    """The topic's agents callable from the turn (TurnSpec.subagents) as its sub-agent types: {file name: text} of
    its home's agents/ folder (`name`, `description`, `tools` = its tool names, `model` = provider/model). A tool
    list it has no tool for gives nothing more (the sub-agent gets fewer tools, never more); a model it cannot name
    (an alias of another engine) is left out: the session's model runs it."""
    out: dict[str, str] = {}
    for name, a in (spec.subagents or {}).items():
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", str(name)).strip("-")[:60]
        if not safe or not isinstance(a, dict):
            continue
        head = [f"name: {safe}", f"description: {_line(a.get('description'))[:1000]}"]
        if a.get("tools"):
            tools: list[str] = []
            for r in a["tools"] if isinstance(a["tools"], list) else str(a["tools"]).split(","):
                kind, _arg, _native = R.parse(str(r).strip())
                tools += [t for t in KIND_TOOLS.get(kind or "", []) if t not in tools]
            head.append(f"tools: {', '.join(tools) or 'read'}")
        model = str(a.get("model") or "").strip()
        if "/" in model:
            head.append(f"model: {cli_model(model)}")
        out[f"{safe}.md"] = "---\n" + "\n".join(head) + "\n---\n\n" + str(a.get("prompt") or "").strip() + "\n"
    return out


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: its environment, its home for this thread, its settings, its instructions file and the
    topic's agents as its sub-agent types (written again each time: an agent turned off is gone)."""
    from maxxing import config
    env = dict(os.environ)
    h = helper.thread_home(run)
    spec = run.spec
    (h / "settings.json").write_text(json.dumps(settings_of(spec), indent=1))
    if spec.fork:                            # a side question: the thread's sessions copied into its own home
        src = home() / "homes" / helper.safe_name(spec.fork) / "sessions"     # noqa: F821 - given by helper.fill
        if src.is_dir():
            shutil.copytree(src, h / "sessions", dirs_exist_ok=True)
    agents = h / "agents"
    shutil.rmtree(agents, ignore_errors=True)
    files = agent_files(spec)
    if files:
        agents.mkdir(mode=0o700)
        for n, text in files.items():
            (agents / n).write_text(text)
    own = [x for x in (spec.instructions, spec.system) if x]
    if not spec.ephemeral:
        from maxxing.engines import mcp_bridge
        helper.servers_of(run)
        own.append(mcp_bridge.note(run.stale, LABEL))
    (h / "MAXXING.md").write_text("\n\n".join(x.strip() for x in own if x and x.strip()))
    try:                                     # Harness's skills, when its Claude folder is not the one it reads
        skills = config.claude_dir() / "skills"
        link = h / "skills"
        if skills.is_dir() and skills.resolve() != (Path.home() / ".claude" / "skills").resolve() \
                and not spec.ephemeral and not link.exists():
            link.symlink_to(skills)
    except OSError:
        pass
    env.pop("MAXXING_CODE_MODEL", None)      # only the turn's model, never one of the server's environment
    env["MAXXING_CODE_HOME"] = str(h)
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        helper.forget_home(run)


def _mc(d) -> dict:
    meta = d.get("_meta") if isinstance(d, dict) else None
    got = meta.get("maxxing-code") if isinstance(meta, dict) else None
    return got if isinstance(got, dict) else {}


def _usage(u) -> dict:
    u = u if isinstance(u, dict) else {}
    return contract.usage(u.get("input"), u.get("output"), u.get("cacheRead"), u.get("cacheWrite"))


class Turn(acp.Turn):
    """One user message run by `maxxing-code acp`."""

    TOOLS = TOOLS
    LOST = re.compile(acp.Turn.LOST.pattern + r"|\bno session\b", re.I)
    IMAGES = True                            # its prompt takes image blocks (promptCapabilities.image)
    INJECT = True                            # a prompt sent during a turn is read before its next model call

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.spent = 0.0                     # this turn's dollars so far (the sum of its model calls)

    def argv(self, binary: str) -> list[str]:
        return [binary, "acp"]

    def _open(self) -> None:
        """The model, the mode and the effort go with the session (`_meta`); a short call opens in an empty folder of
        its home, so it reads none of the folder's instructions and has nothing to read or change there."""
        mine = {"model": cli_model(self.model), "mode": self.mode()}
        if EFFORTS.get(self.spec.effort):
            mine["effort"] = EFFORTS[self.spec.effort]
        meta = {"maxxing-code": mine}
        p = {"mcpServers": acp.servers(self.mcp), "_meta": meta}
        cwd = self.cwd
        if self.spec.fork and self.thread:   # a side question: the copy, in the session's folder, read-only (plan)
            return self._call("session", "session/fork", {"sessionId": self.thread, "cwd": cwd, **p})
        if self.spec.ephemeral:
            cwd = str(helper.thread_home(self.run) / "empty")
            Path(cwd).mkdir(exist_ok=True)
        if self.thread:
            self._call("session", "session/load", {"sessionId": self.thread, "cwd": cwd, **p})
        else:
            self._call("session", "session/new", {"cwd": cwd, **p})

    def mode(self) -> str:
        """Its permission mode: the turn's (Harness's `ask` is `default` with the approvals: acp.Turn._ask), bypass
        inside Harness's walls (they stand in for its questions, as for every engine), `default` for a short call
        (refused all it asks: acp.Turn.allows)."""
        if not self.allows():
            return "default"
        if self.spec.mode == "plan":
            return "plan"
        if self.spec.policy.walled:
            return "bypass"
        return MODES.get(self.spec.mode, "bypass")

    def before_prompt(self) -> list[tuple[str, dict]]:
        return []                            # its mode came with the session

    def plan(self, msg: dict) -> str | None:
        """Its "Ready to code?": a request of kind switch_mode whose options are the modes ("plan" = keep planning),
        the plan in its content."""
        p = msg.get("params") or {}
        call = p.get("toolCall") if isinstance(p.get("toolCall"), dict) else {}
        ids = {str((o or {}).get("optionId") or "") for o in p.get("options") or []}
        if call.get("kind") != "switch_mode" or "plan" not in ids:
            return None
        return acp._text(call.get("content"))

    def name_of(self, up: dict) -> str:
        return str(_mc(up).get("toolName") or up.get("title") or "")

    def question(self, msg: dict) -> bool:
        """Its question to the user is a permission request whose options are the answers (`answer-<n>`)."""
        opts = (msg.get("params") or {}).get("options") or []
        return bool(opts) and all(str((o or {}).get("optionId") or "").startswith("answer-") for o in opts)

    def on(self, up: dict) -> None:
        mc = _mc(up)
        if up.get("sessionUpdate") == "usage_update" and mc and self.live:     # one model call ended
            self.real_model = str(mc.get("model") or "") or self.real_model
            try:
                self.spent += float(mc.get("cost") or 0)
            except (TypeError, ValueError):
                pass
            self._flush()                    # the call's text first, then what it used
            self.tokens(_usage(mc.get("usage")))
        super().on(up)

    def replied(self, res: dict) -> None:
        mc = _mc(res)                        # the whole turn: the reference when it is there
        if not mc:
            return
        if not self.counted:
            self.total(_usage(mc.get("usage")))
        try:
            self.spent = float(mc["cost"])
            self.spend(self.spent)
        except (KeyError, TypeError, ValueError):
            pass

    def price(self) -> float | None:
        return self.spent


class Driver(helper.HelperEngine):
    """Its own rules apply Harness's deny and allow rules in every mode; Harness's walls enclose it in Sandbox
    mode."""
    id, label = ID, LABEL

    def enforces(self, walled: bool = True) -> dict[str, str]:
        out = {"walled": "none", "hidden": "none", "read_only": "none", "network": "none", "deny": "native",
               "allow": "native", "guard": "none", "budget": "helper"}
        if walled:
            out.update(walled="walls", hidden="walls", read_only="walls", network="walls")
        return out

    def fork_ask(self, thread: str, question: str, **kw) -> dict:
        """The side question, said plainly when the installed version cannot fork a session yet."""
        got = version_of_binary()
        if got and _ver(got) < _ver(FORK_SINCE):
            return {"ok": False, "text": "", "cost": 0.0, "duration_ms": 0, "rc": 1,
                    "error": f"Side questions need Maxxing Code {FORK_SINCE} or later (installed: {got}): run "
                             "`maxxing-code update` on the server."}
        return super().fork_ask(thread, question, **kw)

    def unenforceable(self, tools_off: list[str], deny: list[str]) -> list[str]:
        """The rules it has no rule for (a search on its own: its rules count searches as reads): the turn is
        refused with them named. What stays inside the engine (a todo list, a skill, a question) is left to it, as
        with every other engine (sandbox.HARMLESS)."""
        from maxxing.engines import sandbox
        return [str(r) for r in [*tools_off, *deny]
                if native_rules(str(r)) is None and R.parse(str(r))[0] not in sandbox.HARMLESS]


helper.fill(globals())

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))             # noqa: F821 - given by helper.fill
