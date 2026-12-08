"""Engine template for an agent loop of your own: no vendor CLI, the model is called through an API (docs/dev/ENGINES.md,
section 5, "Two kinds of engines").

`loop.py` next to this file is a minimal agent loop (chat completions + shell / read / write tools, its history kept on
disk per thread). Harness's helper runs it as the engine's process, inside Harness's walls, one run per message, exactly
as it would run a vendor's CLI: this module only says how to start it and what its JSON lines mean. Copy the folder to
<workspace>/engines/<id>/ (the file stays named engine.py), rename `acme-api`, replace the loop with yours.

Read README.md first: what you do yourself (the loop and its tools) and what Harness does for you (everything else).
Stdlib only (the helper runs without the server's dependencies).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from maxxing.engines import contract, helper

# ---- 1. who it is ---------------------------------------------------------------------------------------------------
ID, LABEL = "acme-api", "Acme Loop"
PROTOCOL = 2                         # the contract this module was written for (contract.VERSION): checked at load
PIN = "1.0.0"                        # the loop's version
ADAPTER_VERSION = "1"
DEFAULT_MODEL = "openrouter/acme/small"
PROVIDERS = ("openrouter",)          # the key providers it accepts (maxxing/providers.py KEY_PROVIDERS)
API_DOMAINS = ["openrouter.ai"]      # what the loop must reach from a sandbox limited to a few sites
COST_KIND = "estimated"              # a model API says tokens, not dollars: you price them (PRICES below)
WINDOW = 128_000
FORWARDED_ENV = ("MAXXING_ACME_API_BASE", "MAXXING_ACME_API_FAKE")   # test environment the runner unit must receive

# $ per million tokens (input, output), by model as the API names it. A model missing here has no price: its turns
# say `cost_kind: none` and a budget cannot be enforced on them.
PRICES = {"acme/small": (0.4, 1.6), "acme/large": (3.0, 15.0)}

CAPS: dict = {
    "vendor": "Acme", "status": "beta", "auth": ["api_key"],
    "rules": "sandbox",              # no permission rules of its own: file rules hold in Sandbox mode, by Harness's walls
    "resume": True,                  # history on disk per thread (loop.py)
    "steer": True,                   # SIGINT raises in the loop: the step stops, the thread is saved
    "inject": False, "aside": False, "plan_mode": False,
    "approvals": False,              # the loop never asks: the walls decide what it may touch
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "injected",
    "skills": True,
    "mcp": False,                    # the loop has no MCP client: no browser, no devices, no Settings -> MCP server
    "cost": "estimated", "quotas": False, "effort": [], "models": "provider",
    "images": False, "thinking": False, "agents": True, "oneshot": True, "via": [],
    "subagents": False, "ask_user": False, "voice": True,
}

# ---- 2. its tools: name -> (kind, {its input field: the canonical one}) ----------------------------------------------
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "run_shell": ("shell", {"command": "command"}),
    "read_file": ("read", {"path": "file_path"}),
    "write_file": ("write", {"path": "file_path", "content": "content"}),
}


def home() -> Path:
    """Its folder under Harness's state: the loop's threads live in `home()/home/threads`."""
    from maxxing import config
    return config.state_dir("engines", ID)


def binary() -> str | None:
    """The program the helper runs (with the Python of the server): the loop next to this file."""
    f = Path(__file__).with_name("loop.py")
    return str(f) if f.is_file() else None


def version() -> str | None:
    return helper.version_of(binary())          # `loop.py --version`: the file needs `#!/usr/bin/env python3` and +x


def model_of(spec: contract.TurnSpec) -> str:
    return (spec.model or "").strip() or DEFAULT_MODEL


def info(cfg: dict, keys: set[str]) -> dict:
    """Its state for Settings -> Engine: nothing to install, a key to select."""
    from maxxing import providers
    ok = providers.connected(cfg, "openrouter")
    return {"installed": version(), "pinned": PIN, "needs": [] if ok else ["key"]}


def instructions(run: helper.Run) -> str:
    """What the model must know: the folder's CLAUDE.md, the files it imports (only those the turn may read), the turn's
    own instructions, the skills."""
    from maxxing.engines import skills
    spec, parts = run.spec, []
    if not spec.ephemeral:
        for f in [str(Path(run.cwd) / "CLAUDE.md"), *helper.imported_files(run.cwd, spec.policy)]:
            try:
                parts.append(Path(f).read_text(errors="replace"))
            except OSError:
                pass
        parts.append(skills.catalogue(run.cwd))
    parts += [spec.instructions, spec.system]
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def setup(run: helper.Run) -> dict[str, str]:
    """Once per helper process: the loop's environment. The key of the model's provider is already in the process
    environment under the provider's own name (Harness gives the one key selected in Settings -> Providers, and no
    other); the loop gets it as ACME_API_KEY and the provider's OpenAI-compatible URL as ACME_API_BASE."""
    from maxxing import engines, providers
    p = providers.get(engines.provider_of(run.model) or "openrouter") or {}
    env = dict(os.environ)
    env["ACME_API_HOME"] = str(home() / "home")
    (home() / "home").mkdir(parents=True, exist_ok=True, mode=0o700)    # made here: read only in the walls (sandbox.OWN_RW)
    env["ACME_API_BASE"] = os.environ.get("MAXXING_ACME_API_BASE") or p.get("openai", "")
    env["ACME_API_KEY"] = os.environ.get(p.get("env", ""), "")
    if os.environ.get("MAXXING_ACME_API_FAKE"):
        env["ACME_API_FAKE"] = os.environ["MAXXING_ACME_API_FAKE"]
    f = home() / f"instructions-{helper.safe_name(run.tid)}.md"      # the loop reads its system prompt from a file
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(instructions(run))
    env["ACME_API_INSTRUCTIONS"] = str(f)
    return env


def price(model: str, usage: dict) -> float:
    """Dollars for one model call, from the table (0.0 for an unknown model)."""
    p_in, p_out = PRICES.get(model.split("/", 1)[-1], (0.0, 0.0))
    return (usage["input"] * p_in + usage["output"] * p_out) / 1e6


# ---- 3. one user message = one run of the loop ------------------------------------------------------------------------
class Turn(helper.Turn):
    def argv(self, binary: str) -> list[str]:
        """The command line of one turn; the message is written to its stdin. An ephemeral call (`quick`) says which
        kinds of tools the model may have (`only_kinds`, [] = none): offer only those."""
        names = [n for n, (kind, _) in TOOLS.items() if self.spec.only_kinds is None or kind in self.spec.only_kinds]
        a = [sys.executable, binary, "--model", self.model, "--tools", ",".join(names)]
        return a + (["--thread", self.thread] if self.thread else [])

    LOST = re.compile(r"unknown thread", re.I)     # what loop.py says when its history file is gone

    def on(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "session":
            self.thread = ev.get("id") or self.thread
        elif t == "text":
            self.text = str(ev.get("text") or "")
            helper.emit(contract.ev("assistant", text=self.text))
        elif t == "tool":
            name = str(ev.get("name") or "tool")
            kind, fields = TOOLS.get(name, ("other", {}))
            inp = {fields.get(k, k): v for k, v in (ev.get("input") or {}).items()}
            paths = [inp["file_path"]] if kind in contract.WRITE_KINDS and isinstance(inp.get("file_path"), str) else []
            helper.emit(contract.tool_use(str(ev.get("id")), name, kind, inp, paths=paths))
            helper.emit(contract.ev("tool_result", tool_use_id=str(ev.get("id")),
                                    text=contract.clip_text(str(ev.get("output") or "")),
                                    is_error=bool(ev.get("error"))))
        elif t == "usage":
            u = contract.usage(ev.get("input"), ev.get("output"), ev.get("cached"))
            for k, v in u.items():
                self.usage[k] += v
            helper.emit(contract.ev("usage", model=self.model, **u))
            self.spend(self.cost + price(self.model, u))     # past an agent's budget, the helper stops the turn
        elif t == "done":
            self.finished = True        # the loop's own end of turn: an exit 0 without it is a failed turn
        elif t == "error":
            self.errors.append(str(ev.get("message") or "the loop failed"))


# ---- 4. the driver ----------------------------------------------------------------------------------------------------
class Driver(helper.HelperEngine):
    id, label = ID, LABEL


def main(argv: list[str]) -> int:
    return helper.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
