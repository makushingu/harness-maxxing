"""Engine template: make a coding agent CLI run Harness Maxxing's turns (docs/dev/ENGINES.md, "Adding another engine").

Copy this file, rename `acme` and adapt the four marked places. It works as it is with the example CLI next to it
(`fake_acme.py`), and the conformance suite runs it like the shipped engines (server/tests/test_engine_conformance.py).

Two ways to install it, same file:
  - in a Harness installation, without touching its code: <workspace>/engines/acme/engine.py
  - in the product (a pull request): server/maxxing/engines/acme.py (+ "acme" in engines.SHIPPED)

What Harness needs from an engine is ALL in this module: its id, what it can do (CAPS), how its CLI is started
(Turn.argv) and what its output means (Turn.on). Everything else - the message loop, threads, interrupts, the budget,
the sandbox, MCP servers, the memory files - is the shared helper (maxxing/engines/helper.py). Nothing else in
Harness knows this engine: the UI, the journal, Telegram and the agents read Harness events only.

Stdlib only (the helper runs without the server's dependencies).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from maxxing.engines import contract, helper

# ---- 1. who it is ---------------------------------------------------------------------------------------------------
ID, LABEL = "acme", "Acme Agent"
PROTOCOL = 2                         # the contract this module was written for (contract.VERSION): checked at load
PIN = "1.0.0"                        # the CLI version this module was tested with
ADAPTER_VERSION = "1"                # of this module (shown by `python -m maxxing.engines acme --version`)
DEFAULT_MODEL = "openrouter/acme/small"
PROVIDERS = ("openrouter",)          # the key providers it accepts (maxxing/providers.py KEY_PROVIDERS)
# SUBSCRIPTION = {"id": "acme", "label": "Acme subscription", "url": "https://acme.example.com"}   # if it signs in itself
API_DOMAINS = ["openrouter.ai"]      # what it must reach from a sandbox limited to a few sites
COST_KIND = "reported"               # reported (it says dollars) | estimated (you price its tokens) | none
WINDOW = 128_000                     # its context window when it does not say
FORWARDED_ENV = ("MAXXING_ACME_BIN", "FAKE_ACME_DIR")    # environment the turn's process must receive

# What Harness may promise with this engine TODAY. Every key is required; what is False is greyed in the UI and
# refused by the server with the reason - never run on another engine. Start low, raise when it is tested.
CAPS: dict = {
    "vendor": "Acme", "status": "beta", "auth": ["api_key"],
    "rules": "sandbox",              # native: it applies Harness's deny rules and an agent's rules itself (needs a
    #                                  driver that says so in `enforces`) | sandbox: only inside Harness's Sandbox mode
    "resume": True,                  # a session goes on in the same thread
    "steer": True,                   # a new message may cut the running turn short (needs a clean interrupt)
    "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"],  # full access, or inside Harness's walls
    "sandbox": "harness",            # Harness puts the CLI in its own walls (engines/sandbox.py)
    "memory": "injected",            # CLAUDE.md + memory.md are given by this module (instructions below)
    "skills": True, "mcp": False, "cost": "reported", "quotas": False, "effort": [], "models": "provider",
    "images": False, "thinking": False, "agents": True, "oneshot": True, "via": [],
    "subagents": False, "ask_user": False, "voice": True,
}

# ---- 2. its tools: name -> (kind, {its input field: the canonical one}) ----------------------------------------------
# kinds: contract.TOOL_KINDS (shell, read, write, edit, search, fetch, web_search, mcp, subagent, todo, skill, plan,
# ask_user, other); canonical input fields: contract.INPUT_FIELDS. The UI, the rules and the approvals go by kind.
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "run": ("shell", {"cmd": "command"}),
    "create": ("write", {"path": "file_path", "text": "content"}),
    "open": ("read", {"path": "file_path"}),
}


def home() -> Path:
    """Its folder under Harness's state (sessions, sign-in, the thread map)."""
    from maxxing import config
    return config.state_dir("engines", ID)


def binary() -> str | None:
    """The CLI: MAXXING_ACME_BIN (tests), the one of the PATH, else None (not installed)."""
    import shutil
    return os.environ.get("MAXXING_ACME_BIN") or shutil.which("acme-agent")


def version() -> str | None:
    return helper.version_of(binary())


def model_of(spec: contract.TurnSpec) -> str:
    return (spec.model or "").strip() or DEFAULT_MODEL


def info(cfg: dict, keys: set[str]) -> dict:
    """Its state for Settings -> Engine: {installed, pinned, needs: ["install" | "key" | ...]}."""
    from maxxing import providers
    installed = version()
    ok = providers.connected(cfg, "openrouter")
    return {"installed": installed, "pinned": PIN,
            "needs": [n for n, missing in (("install", not installed), ("key", not ok)) if missing]}


def setup(run: helper.Run) -> dict[str, str]:
    """Once per helper process: the CLI's environment (its own folders under Harness's state, never the user's)."""
    env = dict(os.environ)
    env["ACME_HOME"] = str(home() / "home")
    (home() / "home").mkdir(parents=True, exist_ok=True, mode=0o700)    # made here: read only in the walls (sandbox.OWN_RW)
    return env


def instructions(run: helper.Run) -> str:
    """What the model must know and the CLI does not load by itself: the folder's CLAUDE.md, the files it imports
    (only those the turn may read: helper.imported_files), the turn's own instructions, the skills."""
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


# ---- 3. one user message = one run of the CLI -------------------------------------------------------------------------
class Turn(helper.Turn):
    def argv(self, binary: str) -> list[str]:
        """The command line of one turn. The message is written to its stdin."""
        # (the instructions go in a file: a command line is visible in `ps` and limited to 128 KiB)
        f = home() / "prompts" / f"{helper.safe_name(self.run.tid)}.md"
        f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        f.write_text(instructions(self.run))
        a = [binary, "run", "--json", "--model", self.model, "--instructions-file", str(f)]
        return a + (["--resume", self.thread] if self.thread else [])

    # what its stderr says when the thread to resume is gone: Harness starts a new one and gives it the history
    LOST = re.compile(r"session not found", re.I)

    def on(self, ev: dict) -> None:
        """One JSON line of the CLI -> Harness events (helper.emit). Keep `self.thread`, `self.text`, `self.usage`,
        the cost (`self.spend`) and `self.errors` up to date: the helper builds the `result` from them."""
        t = ev.get("type")
        if t == "session":
            self.thread = ev.get("id") or self.thread          # the CLI's own id of the thread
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
            self.spend(self.cost + float(ev.get("cost") or 0))  # past an agent's budget, the helper stops the turn
        elif t == "error":
            self.errors.append(str(ev.get("message") or "Acme error"))
        elif t == "done":
            self.finished = True        # its own end of turn: a CLI that exits 0 without it is a failed turn


# ---- 4. the driver: what Harness asks about this engine ---------------------------------------------------------------
def cleanup(run: helper.Run) -> None:
    """When the helper ends: the instructions file of an ephemeral (short) call is not kept."""
    if run.spec.ephemeral:
        (home() / "prompts" / f"{helper.safe_name(run.tid)}.md").unlink(missing_ok=True)


class Driver(helper.HelperEngine):
    id, label = ID, LABEL
    # enforces(): the default of a helper engine - in Sandbox mode every rule of a Policy is applied by Harness's
    # walls (outside it none: CAPS `rules: "sandbox"`), the budget by the helper. An engine with permission rules of
    # its own says so (`rules: "native"`, `enforces`, `unenforceable`) and must really apply them in every mode.
    # NOTE = "what changes with this engine" for Settings -> Engine (a string or a list of short English sentences).


def main(argv: list[str]) -> int:
    return helper.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
