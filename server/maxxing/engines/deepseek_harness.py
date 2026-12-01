"""DeepSeek Harness helper: runs a Harness turn with DeepSeek's agent harness (`dsh`).

    python -m maxxing.engines deepseek-harness      (Harness's helper protocol: engines/helper.py)

Each message is one `dsh headless --json` run, the message on its stdin; its JSON lines become Harness events: the
session id first, per model step its text / thinking / tool calls and results, the step's tokens (`usage`), then the
end of the turn. It says tokens, not dollars: the cost is an estimate at list prices (engines/pricelist.py).

Its own: each Harness thread gets a dsh home of its own (<state>/engines/deepseek-harness/homes/<thread>: DSH_HOME)
with its sessions, the one file dsh reads its instructions from (AGENTS.md) and a config patch naming the provider
and the model of the turn (the key stays in the environment: `apiKeyEnv`). dsh has a sandbox and approvals of its
own: Harness turns them off (`danger-full-access`, never ask) - what a turn may do is Harness's walls in Sandbox mode
(CAPS `rules: "sandbox"`); a short internal call runs read-only.

dsh is a Node.js program that needs a recent Node (NODE_MIN): when the server's is older, `install` downloads the
official Node.js build into the engine's own folder (checksum verified), used by this engine only.
DeepSeek calls it a developer preview: its output and options may change with a version (the version is pinned).
Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

from maxxing.engines import contract, helper, pricelist

ID, LABEL = "deepseek-harness", "DeepSeek Harness"
PROTOCOL = 2
PROVIDERS = ("openrouter",)                  # key providers it accepts (providers.KEY_PROVIDERS)
CAPS: dict = {
    "vendor": "DeepSeek", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True, "steer": True,
    "inject": False, "aside": False, "plan_mode": False, "approvals": False, "modes": ["bypass", "sandbox"],
    "sandbox": "harness", "memory": "injected", "skills": True, "mcp": False, "cost": "estimated", "quotas": False,
    "effort": [], "models": "provider", "images": False, "thinking": True, "agents": True, "oneshot": True,
    "via": [], "subagents": False, "ask_user": False, "voice": True,
}
FORWARDED_ENV = ("MAXXING_DEEPSEEK_HARNESS_BIN", "FAKE_DSH_DIR", "MAXXING_PRICES_URL")
PIN = "0.2.2-rc.5"                           # the dsh version Harness was tested with
PACKAGE = "@deepseek-ai/dsh"
NODE_MIN = (24, 9, 0)                        # what that version asks of Node.js
NODE_PIN = "24.23.0"                         # the Node.js downloaded when the server's is older
NODE_DIST = "https://nodejs.org/dist"
ADAPTER_VERSION = "1"
COST_KIND = "estimated"
DEFAULT_MODEL = "openrouter/deepseek/deepseek-v4.1-flash"
VENDOR_MODELS = "openrouter/deepseek/"       # its vendor's models in the catalogue (the chat's list)
WINDOW = 1_048_576
API_DOMAINS = ["openrouter.ai"]
ROUTE = "harness"                            # the provider route written in its config patch
NOTE = ["DeepSeek publishes it as a developer preview: a new version may change how it behaves.",
        "It is a large program (about 1.3 GB installed) and needs a recent Node.js, which Harness downloads for it "
        "when the server's is older.",
        "MCP servers are not given to it yet."]

# dsh's tool -> (kind, {its input field: Harness's}); its file tools already use Harness's field names
TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "bash": ("shell", {}), "pwsh": ("shell", {}),
    "read": ("read", {}), "read_image": ("read", {}),
    "write": ("write", {}),
    "edit": ("edit", {}), "apply_patch": ("edit", {}), "str_replace_editor": ("edit", {"path": "file_path"}),
    "glob": ("search", {}), "grep": ("search", {}),
    "ask_user_question": ("ask_user", {}),
    "exit_plan_mode": ("plan", {}),
}


# -- paths and install -------------------------------------------------------------------------------------------

def home() -> Path:
    from maxxing import config
    return config.state_dir("engines", ID)


def _package() -> Path:
    return home() / "npm" / "node_modules" / PACKAGE


def binary() -> str | None:
    """The pinned dsh (installed by Harness), MAXXING_DEEPSEEK_HARNESS_BIN (tests), else None."""
    explicit = os.environ.get("MAXXING_DEEPSEEK_HARNESS_BIN")
    if explicit:
        return explicit
    b = _package() / "lib" / "bin.js"
    return str(b) if b.is_file() and node() else None


def node() -> str | None:
    """A Node.js recent enough for dsh: the engine's own download, else the server's."""
    own = home() / "node" / "bin" / "node"
    if own.is_file():
        return str(own)
    system = shutil.which("node")
    return system if helper.node_version(system) >= NODE_MIN else None


def command(binary: str) -> list[str]:
    """How the program is started: a script of the tests by Python, dsh by its Node.js."""
    return [sys.executable, binary] if binary.endswith(".py") else [node() or "node", binary]


def version() -> str | None:
    if os.environ.get("MAXXING_DEEPSEEK_HARNESS_BIN"):
        return helper.version_of(binary())
    try:                                     # (no process: its start is slow)
        return str(json.loads((_package() / "package.json").read_text())["version"]) if binary() else None
    except (OSError, ValueError, KeyError):
        return None


def install_node() -> tuple[bool, str]:
    """The official Node.js build NODE_PIN into <home>/node, its checksum checked against the published list."""
    import tarfile
    import urllib.request
    system, arch = helper.machine()
    if system not in ("linux", "darwin"):
        return False, f"{LABEL} needs Node.js {'.'.join(map(str, NODE_MIN))} or newer: install it, then retry"
    name = f"node-v{NODE_PIN}-{system}-{arch}"
    base = f"{NODE_DIST}/v{NODE_PIN}"
    d = home()
    tmp = d / f"{name}.tar.xz"
    try:
        with urllib.request.urlopen(f"{base}/SHASUMS256.txt", timeout=60) as r:
            sums = r.read().decode()
        want = next((ln.split()[0] for ln in sums.splitlines() if ln.strip().endswith(f"{name}.tar.xz")), "")
        if not want:
            return False, f"Node.js {NODE_PIN} has no build for this machine ({system} {arch})"
        h = hashlib.sha256()
        with urllib.request.urlopen(f"{base}/{name}.tar.xz", timeout=600) as r, open(tmp, "wb") as f:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != want:
            return False, "the Node.js download does not match its published checksum"
        shutil.rmtree(d / name, ignore_errors=True)
        with tarfile.open(tmp) as t:
            try:
                t.extractall(d, filter="tar")
            except TypeError:                # a Python before extraction filters
                t.extractall(d)
        shutil.rmtree(d / "node", ignore_errors=True)
        (d / name).rename(d / "node")
    except Exception as e:  # noqa: BLE001 - offline, disk full: said
        return False, f"could not download Node.js {NODE_PIN}: {type(e).__name__}: {e}"[:300]
    finally:
        tmp.unlink(missing_ok=True)
    return True, NODE_PIN


def install(version: str = PIN) -> tuple[bool, str]:
    """Install the pinned dsh (npm, no install scripts), and a Node.js for it when the server's is too old."""
    if not node():
        ok, msg = install_node()
        if not ok:
            return False, msg
    return helper.npm_install(sys.modules[__name__], f"{PACKAGE}@{version}", version)


# -- model, state ------------------------------------------------------------------------------------------------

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
    from maxxing import providers
    return [m["id"] for m in providers.catalog("openrouter", max_age_s) if m["id"].startswith(VENDOR_MODELS)]


def info(cfg: dict, keys: set[str]) -> dict:
    """Its state for the API: installed / pinned version, whether the provider of its model has its key."""
    from maxxing import providers
    installed = version()
    ok = providers.connected(cfg, model_setting(cfg).split("/", 1)[0])
    return {"installed": installed, "pinned": PIN,
            "needs": [n for n, missing in (("install", not installed), ("key", not ok)) if missing]}


def dsh_home(tid: str) -> Path:
    return home() / "homes" / helper.safe_name(tid)


def patch(model: str) -> str:
    """dsh's config patch (YAML) for this turn: one provider route on the provider's OpenAI-compatible API, its key
    read from the environment, and that route's model as the default of every agent."""
    from maxxing import providers
    pid, _, name = model.partition("/")
    p = providers.get(pid) or {}
    if not name or not p.get("openai"):
        return "[]\n"                        # not a model of a provider it accepts: dsh says what is missing
    q = json.dumps                           # (a JSON string is a YAML string)
    return (f"- id: llm-pi-ai\n  config:\n    providers:\n      {ROUTE}:\n        apiKeyEnv: {p['env']}\n"
            f"        api: openai-completions\n        baseURL: {q(p['openai'])}\n        models:\n"
            f"          - id: {q(name)}\n"
            f"- id: agent-default-model\n  config:\n    provider: {ROUTE}\n    model: {q(name)}\n")


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: dsh's environment, its home for this thread, its instructions and its config patch."""
    env = dict(os.environ)
    h = dsh_home(run.tid)
    h.mkdir(parents=True, exist_ok=True, mode=0o700)
    (h / "AGENTS.md").write_text(helper.instructions(run))
    (h / "cordis.patch.yml").write_text(patch(run.model))
    env["DSH_HOME"] = str(h)
    own = home() / "node" / "bin"
    if own.is_dir():                         # what dsh starts with `node` is the same Node.js
        env["PATH"] = f"{own}{os.pathsep}{env.get('PATH', '')}"
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        shutil.rmtree(dsh_home(run.tid), ignore_errors=True)


# -- one message -------------------------------------------------------------------------------------------------

class Turn(helper.Turn):
    """One user message run by `dsh headless --json`; its events translated as they come."""

    LOST = re.compile(r"session .* does not exist", re.I)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.step: list[dict] = []           # the content of the model step running: said after its `usage`
        self.early = ""                      # an error said before anything else (a session that is gone)
        self.open: set[str] = set()          # tool calls without their result yet
        self.priced = self.model[len("openrouter/"):] if self.model.startswith("openrouter/") else self.model

    def argv(self, binary: str) -> list[str]:
        mode = "read-only" if self.spec.only_kinds is not None else "danger-full-access"
        a = [*command(binary), "headless", "--json", "--permission-mode", mode, "--approval-policy", "never"]
        for d in self.spec.add_dirs:
            if isinstance(d, str) and d.startswith("/"):
                a += ["--add-dir", d]
        return a + (["--session-id", self.thread] if self.thread else [])     # the message goes on stdin

    def seen(self, ev: dict) -> None:
        if ev.get("type") == "error" and not self.started:
            self.early = str(ev.get("message") or "")      # no `init`: a lost thread is still a clean restart
            return
        if ev.get("type") == "session":
            self.thread = ev.get("sessionId") or self.thread
            return
        self.start()
        self.on(ev)

    def on(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "text" and str(ev.get("text") or "").strip():
            self.text = str(ev["text"]).strip()
            self.step.append(contract.ev("assistant", text=self.text))
        elif t == "thinking" and str(ev.get("text") or "").strip():
            self.step.append(contract.ev("thinking", text=str(ev["text"]).strip()))
        elif t == "tool_call":
            name = str(ev.get("tool") or "tool")
            kind, fields = TOOLS.get(name, ("other", {}))
            raw = ev.get("input") if isinstance(ev.get("input"), dict) else {}
            inp = {fields.get(k, k): v for k, v in raw.items()}
            paths = [inp["file_path"]] if kind in contract.WRITE_KINDS and isinstance(inp.get("file_path"), str) else []
            self.step.append(contract.tool_use(str(ev.get("callId") or ""), name, kind, inp, paths=paths))
            self.open.add(str(ev.get("callId") or ""))
        elif t == "tool_result":
            self.open.discard(str(ev.get("callId") or ""))
            out = ev.get("result")
            out = out if isinstance(out, str) else ("" if out is None else json.dumps(out))
            self.step.append(contract.ev("tool_result", tool_use_id=str(ev.get("callId") or ""),
                                         text=contract.clip_text(out), is_error=ev.get("status") != "completed"))
        elif t == "status" and ev.get("phase") == "step_end":
            u = ev.get("usage") or {}
            got = contract.usage(u.get("inputTokens"), u.get("outputTokens"), u.get("cacheReadTokens"),
                                 u.get("cacheWriteTokens"))
            for k, v in got.items():
                self.usage[k] += v
            self.flush(contract.ev("usage", model=self.model, **got) if any(got.values()) else None)
            self.spend(pricelist.cost(self.priced, self.usage))
        elif t == "final":
            self.flush()
            reason = ev.get("reason") or {}
            if reason.get("kind") == "completed":
                self.finished = True
                self.text = str(ev.get("text") or "").strip() or self.text
            elif reason.get("kind") == "error":
                self.fail(reason.get("error"))
            elif not self.interrupted:       # cancelled, or a kind this module does not know: not a whole answer
                self.interrupted = True
        elif t == "error" and not self.interrupted:        # (cut short, it says its session was closed: not an error)
            self.fail(ev)

    def fail(self, e) -> None:
        e = e if isinstance(e, dict) else {}
        msg = str(e.get("message") or "DeepSeek Harness error")
        code = str(e.get("code") or "")
        text = f"{code}: {msg}" if code else msg
        if text not in self.errors:
            self.errors.append(text[:2000])
            self.step.append(contract.ev("assistant", text=f"API Error ({code or ID}): {msg[:1500]}",
                                         error=(code or ID)[:60]))
        self.flush()

    def flush(self, usage: dict | None = None) -> None:
        """The step's events, its `usage` first (what follows it up to the next `usage` belongs to that call)."""
        if usage is not None:
            helper.emit(usage)
        for e in self.step:
            helper.emit(e)
        self.step = []

    def done(self) -> None:
        if self.started:
            for uid in sorted(self.open):    # a tool dsh never closed (the turn was cut): closed here
                self.step.append(contract.ev("tool_result", tool_use_id=uid, text="(interrupted)", is_error=True))
            self.open.clear()
            self.flush()
        elif self.early and not (self.thread and self.LOST.search(self.early)):
            self.errors.append(self.early[:2000])


class Driver(helper.HelperEngine):
    """Harness's walls apply what a Policy shapes, in Sandbox mode only (helper.HelperEngine.enforces)."""
    id, label = ID, LABEL

    def estimate_cost(self, model: str, usage: dict) -> float:
        return pricelist.cost(model[len("openrouter/"):] if model.startswith("openrouter/") else model, usage)


def main(argv: list[str]) -> int:
    return helper.main(argv, sys.modules[__name__])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
