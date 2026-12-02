"""Antigravity helper: runs a Harness turn with Google's Antigravity CLI (`agy`).

    python -m maxxing.engines antigravity    (Harness's helper protocol: engines/helper.py)

Antigravity is driven over the Agent Client Protocol (`agy acp`, engines/acp.py). One run per message; the message, the
MCP servers and their secrets go on its stdin. It is a static binary, not an npm package: Harness downloads the
pinned build from Google's own release bucket and checks its sha512 (values pinned below, from Google's manifest).

Its own: each Harness thread gets a home of its own (<state>/engines/antigravity/homes/<thread>, given by its flag
`--gemini-dir`: the turn's HOME is not changed), which holds its sessions and the one file it reads its personal
instructions from (AGENTS.md: the folder's CLAUDE.md, its imports, the turn's instructions, the skills). It does not read a
folder's CLAUDE.md by itself (only AGENTS.md and GEMINI.md of the folder, if there are any), so nothing is read twice.
The key is given by environment (GEMINI_API_KEY) and the client selects its "gemini-api-key" method (`authenticate`);
nothing is written to a file, and its Google sign-in is never started. Its mode "asks nothing" by a flag of its
command line: what a turn may do is Harness's walls in Sandbox mode (CAPS `rules: "sandbox"`). Switched off: its
telemetry and its self-update (a run lasts one message; the version is pinned).

It says the tokens of each turn, not dollars: the cost is an estimate at list prices (engines/pricelist.py) for the
models whose price is in the catalogue under the same name. Stdlib only.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
from pathlib import Path

from maxxing.engines import acp, contract, helper, pricelist

ID, LABEL = "antigravity", "Antigravity"
PROTOCOL = 2
PROVIDERS = ("gemini",)                      # key providers it accepts (providers.KEY_PROVIDERS): Gemini models only
CAPS: dict = {
    "vendor": "Google", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True,
    "cost": "estimated", "quotas": False, "effort": [], "models": "provider", "images": False, "thinking": True,
    "agents": True, "oneshot": True, "via": [], "subagents": False, "ask_user": False, "voice": True,
}
BIN_ENV, BIN_PATH = "MAXXING_ANTIGRAVITY_BIN", "bin/agy"
FORWARDED_ENV = (BIN_ENV, "FAKE_ANTIGRAVITY_DIR")    # what the runner unit receives (the binary, the test double)
PIN = "1.5.21"                               # the Antigravity CLI version Harness was tested with
ADAPTER_VERSION = "1"
COST_KIND = "estimated"
# Flash 3.8 at medium thinking: the newest fast model, cheap on a pay-per-token key and a 1M-token window, with enough
# reasoning for coding turns (its own default, Pro at low thinking, costs several times more per turn).
DEFAULT_MODEL = "gemini/gemini-3.8-flash-medium"
WINDOW = 1_048_576
API_DOMAINS = ["generativelanguage.googleapis.com"]
NOTE = ["Gemini models only, paid with your Gemini API key; its cost is an estimate at list prices for the models "
        "that have one, else none (a budget is then refused).",
        "It has a scheduler of its own and a remote-control mode with no documented way to switch them off: use "
        "Harness's scheduled jobs.",
        "Installing it downloads 271 MB."]

# Google's release manifest, pinned: (system, arch) -> (tarball, sha512). The tarball holds one program, `antigravity`.
_BASE = f"https://storage.googleapis.com/antigravity-public/antigravity-cli/{PIN}-6662629461196800"
BUILDS = {
    ("linux", "x64"): (f"{_BASE}/linux-x64/cli_linux_x64.tar.gz",
                       "bc704c0539f15dcf6f9b0661a68a2a5c18d63ef5e87061b677200e0c2f44cb93ab8920fd3db609cd54b0615596207"
                       "34955112fdc64900ddaa7c48ad621dc06ae"),
    ("linux", "arm64"): (f"{_BASE}/linux-arm/cli_linux_arm64.tar.gz",
                         "1a8bba2c2a1397b614be1df2101c5dad3f238a56332831ff464079ddafa1e893f6b5a68fb05a0f316e50ae4b5297"
                         "acba93c1ddef230bcfe1192d23c14c49623d"),
    ("darwin", "x64"): (f"{_BASE}/darwin-x64/cli_mac_x64.tar.gz",
                        "1127942c313690d61522fcb7f23d33b4763e04a6ec0bfae3a79a1fb00bdc529f11b82223f74b4edc57a870381cc"
                        "c295258a0f352a0b3d1adb6685644b43f9e8e"),
    ("darwin", "arm64"): (f"{_BASE}/darwin-arm/cli_mac_arm64.tar.gz",
                          "57774b4dfe6450f0be611f108fb5321d821291631fcee9372f4630d373426a41085b22883c4b33540f28e9b666b6"
                          "4a4dc21b45f42059223ec373e5ed1ef288fe"),
}

# The models `agy` offers a Gemini API key (session/new), as `<model>-<thinking level>`: a short static list, since a
# key provider has no catalogue
_LEVELS = {"gemini-4-neon": "low medium high", "gemini-4-carbon": "low medium high",
           "gemini-4-hydrogen": "low medium high", "gemini-4-argon": "low medium high",
           "gemini-3.8-flash": "low medium high", "gemini-3.7-flash": "low medium high",
           "gemini-3.6-flash": "low medium high", "gemini-3.1-pro": "low high"}
MODELS = [f"gemini/{m}-{lv}" for m, lvs in _LEVELS.items() for lv in lvs.split()]
FAILURE = "\u26a0 agent executor error"       # how it says a model call failed, as an answer
_LEVEL = re.compile(r"-(low|medium|high|xhigh)$")

# its tool -> (kind, {its input field: Harness's}); the tool keeps its own name
_PATH = {"Path": "file_path", "Content": "content"}
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "run_command": ("shell", {"CommandLine": "command"}),
    "write_file": ("write", _PATH), "write_to_file": ("write", _PATH),
    "replace_file_content": ("edit", _PATH), "multi_replace_file_content": ("edit", _PATH),
    "sed_file": ("edit", _PATH),
    "read_file": ("read", _PATH), "view_file": ("read", _PATH),
    "list_dir": ("search", {}), "find_by_name": ("search", {}), "grep_search": ("search", {}),
    "read_url_content": ("fetch", {}),
    "search_web": ("web_search", {}),
    "invoke_subagent": ("subagent", {}), "browser_subagent": ("subagent", {}), "run_workflow": ("subagent", {}),
    "update_steps": ("todo", {}),
    "ask_question": ("ask_user", {}), "ask_permission": ("ask_user", {}),
}


def install(version: str = PIN) -> tuple[bool, str]:
    """The pinned build of Google's release bucket into <home>/bin/agy, its sha512 checked against the pinned one."""
    import tarfile
    import urllib.request
    if version != PIN:
        return False, f"{LABEL} {version} is not available: Harness is tested with {PIN}"
    system, arch = helper.machine()
    if Path("/etc/alpine-release").exists():
        system = "musl"                      # (Google publishes a separate build for it that is not pinned here)
    if (system, arch) not in BUILDS:
        return False, f"{LABEL} is not available for this platform ({system} {arch})"
    url, want = BUILDS[(system, arch)]
    d = home()
    tmp, out = d / "download.tar.gz", d / "bin" / "agy"
    try:
        d.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha512()
        with urllib.request.urlopen(url, timeout=600) as r, open(tmp, "wb") as f:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != want:
            return False, f"the {LABEL} download does not match its pinned checksum"
        out.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tmp) as t:         # the one program, copied by hand: nothing else of the archive is written
            member = next((m for m in t.getmembers() if m.isfile() and m.name.lstrip("./") == "antigravity"), None)
            src = t.extractfile(member) if member else None
            if src is None:
                return False, f"the {LABEL} download holds no program"
            with src, open(f"{out}.part", "wb") as f:
                shutil.copyfileobj(src, f, 1 << 20)
        os.chmod(f"{out}.part", 0o755)
        os.replace(f"{out}.part", out)
    except Exception as e:  # noqa: BLE001 - offline, disk full: said
        return False, f"could not download {LABEL} {PIN}: {type(e).__name__}: {e}"[:300]
    finally:
        tmp.unlink(missing_ok=True)
    return True, PIN


def models(max_age_s: float = 3600) -> list[str]:
    """The chat's list: what `agy` offers a Gemini key (any other `gemini/<model>-<level>` can be typed)."""
    return list(MODELS)


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: its environment, its home for this thread and its personal instructions file."""
    key = os.environ.get("GEMINI_API_KEY", "")
    env = {k: v for k, v in os.environ.items()          # no other Google credential, no Vertex, no project of the server
           if not k.startswith(("GEMINI_", "GOOGLE_", "GCLOUD_", "CLOUDSDK_"))}
    h = helper.thread_home(run)
    (h / "AGENTS.md").write_text(helper.instructions(run))
    env.update(AGY_CLI_DISABLE_AUTO_UPDATE="true")
    if run.model.partition("/")[0] == "gemini" and key:
        env["GEMINI_API_KEY"] = key          # the only name it reads (the key never goes to a file)
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        helper.forget_home(run)


def priced(model: str) -> str:
    """The catalogue's id of a model (`gemini/gemini-3.8-flash-medium` -> `google/gemini-3.8-flash`); a model the
    catalogue names differently has no price (the cost is then "none")."""
    return "google/" + _LEVEL.sub("", model.split("/", 1)[-1])


class Turn(acp.Turn):
    """One user message run by `agy acp`."""

    AUTH = "gemini-api-key"                  # it needs this method selected even with the key in its environment
    TOOLS = TOOLS

    def argv(self, binary: str) -> list[str]:
        # "asks nothing" is a flag, not a mode; a short internal call starts without it and is refused what it asks
        return [binary, "acp", "--gemini-dir", str(helper.thread_home(self.run)), "--disable-telemetry"] + (
            ["--dangerously-skip-permissions"] if self.allows() else [])

    def _model_id(self) -> str:
        pid, _, name = self.model.partition("/")
        return name if pid == "gemini" else ""

    def before_prompt(self) -> list[tuple[str, dict]]:
        """Its model is chosen per session, after session/new and after every session/load (a load forgets it)."""
        name = self._model_id()
        return [("session/set_model", {"modelId": name})] if name else []

    def _reply(self, what: str, msg: dict) -> None:
        if what == "before session/set_model" and msg.get("error"):    # not the model asked for: no turn on another
            return self._fail(f"{self.model}: {(msg['error'] or {}).get('message') or 'model refused'}")
        super()._reply(what, msg)

    def name_of(self, up: dict) -> str:
        return str(up.get("name") or "")

    def on(self, up: dict) -> None:
        # a provider error (wrong key, quota) is not an ACP error: the turn ends normally with this line as its answer
        say = acp._text(up.get("content")) if up.get("sessionUpdate") == "agent_message_chunk" else ""
        if self.live and say.lstrip().startswith(FAILURE):
            return self._fail(say.strip(), close=False)
        super().on(up)

    def tool(self, name: str, acp_kind: str, raw: dict) -> tuple[str, dict, str]:
        if name.startswith("mcp_"):          # its MCP tools are `mcp_<server>_<tool>`
            for s in sorted(self.mcp, key=len, reverse=True):
                if name.startswith(f"mcp_{re.sub(r'[^A-Za-z0-9]', '_', s)}_"):
                    return "mcp", dict(raw), s
        kind, inp, srv = super().tool(name, acp_kind, raw)
        if kind == "todo" and isinstance(inp.get("steps"), list):
            inp = {"todos": [{"content": str(s.get("title") or ""),
                              "status": s.get("status") if s.get("status") in ("in_progress", "completed")
                              else "pending"} for s in inp["steps"] if isinstance(s, dict)]}
        return kind, inp, srv

    def replied(self, res: dict) -> None:
        u = res.get("usage")                 # the turn's tokens; the cached ones are counted apart from the input
        if isinstance(u, dict):
            self.total(contract.usage(u.get("inputTokens"), u.get("outputTokens"), u.get("cachedReadTokens"),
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
