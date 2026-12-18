"""Unharnessed helper: runs a Harness turn with the Unharnessed coding agent.

    python -m maxxing.engines unharnessed    (Harness's helper protocol: engines/helper.py)

Unharnessed (MIT, unharnessed.dev) is a Rust harness whose model has one tool, a persistent Python REPL: reading a
file, searching, patching and starting a server are Python the model writes. It is driven over the Agent Client
Protocol (`unharnessed --mode acp`, engines/acp.py). One run per message; the message, the MCP servers and their
secrets go on its stdin. It is a static binary with a folder of kernel sources beside it, not an npm package: Harness
downloads the pinned release of its GitHub repository and checks its sha256 (values pinned below, from the release's
own `.sha256` files), then builds the Python kernel once (`--unharnessed-bootstrap`, needs `uv`).

Its own: each Harness thread gets an agent folder of its own (<state>/engines/unharnessed/homes/<thread>:
UNHARNESSED_CODING_AGENT_DIR), which holds its sessions and the one global file it reads its instructions from
(AGENTS.md: the folder's imports, the turn's instructions, the skills). It reads the CLAUDE.md of the folder and of
every parent by itself, and nothing can switch that off in ACP mode (`--no-context-files` is ignored there), so the
folder's own CLAUDE.md is not repeated in that file. The provider and the model are its flags (`--provider`,
`--model`) and the key is the one variable it reads for that provider: nothing is written to a file. It never asks
before running anything: what a turn may do is Harness's walls in Sandbox mode (CAPS `rules: "sandbox"`). Its kernel
is shared by all threads (<home>/kernel-venv).

It says the size of the context and its own running cost, not the tokens of each call: a turn's cost is "none" (a
budget is refused) rather than a guess. Stdlib only.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from maxxing.engines import acp, helper

ID, LABEL = "unharnessed", "Unharnessed"
PROTOCOL = 2
# key providers it accepts (providers.KEY_PROVIDERS) -> its own name for them; the key is read from the variable
# that Harness's provider already names (OPENROUTER_API_KEY, GEMINI_API_KEY...), the same one in both
PROVIDER_NAMES = {"openrouter": "openrouter", "anthropic": "anthropic", "openai": "openai", "gemini": "google",
                  "mistral": "mistral", "xai": "xai", "deepseek": "deepseek", "groq": "groq"}
PROVIDERS = tuple(PROVIDER_NAMES)
CAPS: dict = {
    "vendor": "Unharnessed", "status": "beta", "rules": "sandbox", "auth": ["api_key"], "resume": True,
    "steer": True, "inject": False, "aside": False, "plan_mode": False, "approvals": False,
    "modes": ["bypass", "sandbox"], "sandbox": "harness", "memory": "injected", "skills": True, "mcp": True,
    "cost": "none", "quotas": False, "effort": [], "models": "provider", "images": True, "thinking": True,
    "agents": True, "oneshot": True, "via": [], "subagents": False, "ask_user": False, "voice": True,
}
BIN_ENV, BIN_PATH = "MAXXING_UNHARNESSED_BIN", "pkg/unharnessed/unharnessed"
FORWARDED_ENV = (BIN_ENV, "FAKE_UNHARNESSED_DIR")    # what the runner unit receives (the binary, the test double)
PIN = "0.0.10"                               # the Unharnessed version Harness was tested with
ADAPTER_VERSION = "1"
COST_KIND = "none"
DEFAULT_MODEL = "openrouter/qwen/qwen3-coder-next"
WINDOW = 128_000                             # until it says its own (the model's window, in every update)
API_DOMAINS = ["openrouter.ai", "api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com",
               "api.mistral.ai", "api.deepseek.com", "api.x.ai", "api.groq.com"]
NOTE = ["Its one tool is a Python REPL: a command and a file change both show as a Python cell, so the Changes view "
        "does not list the files it wrote.",
        "It says no cost, so a budget is refused. It has no sub-agents, no memory and no permission prompts by "
        "design: Harness's folder memory and, in Sandbox mode, its walls apply.",
        "It reads the CLAUDE.md of the folder and of its parents itself, without following their imports: "
        "only the folder's own imports are given, so the project's and the workspace's memory files are not. Its own "
        "skills folders (~/.unharnessed/skills, .agents/skills) are not switched off.",
        "The first install downloads about 120 MB and builds its Python kernel (about 30 s, needs `uv`)."]

# the pinned release (a tag of its GitHub repository): (system, arch) -> (archive, sha256). The archive holds one
# folder, `unharnessed/`: the program, its kernel sources (`unharnessed-runtime/`) and its bundled skills.
_BASE = f"https://github.com/unharnessed-agent/Unharnessed/releases/download/vscode-v{PIN}"
BUILDS = {
    ("linux", "x64"): (f"{_BASE}/unharnessed-linux-x64.tar.gz",
                       "2f52bea400a249177805b72d42596fa5f0ca4fed3a1e679a67db3610996d8c2e"),
    ("linux", "arm64"): (f"{_BASE}/unharnessed-linux-arm64.tar.gz",
                         "4f5e62f3c6a89f2b0ab7e3445478093bb3eecd04c1c48e56cf6984c29cb77f20"),
    ("darwin", "x64"): (f"{_BASE}/unharnessed-darwin-x64.tar.gz",
                        "90386c8c5d2bd850d7642d4f1842b30873830ef8bb8f72c999cb51273d2fd811"),
    ("darwin", "arm64"): (f"{_BASE}/unharnessed-darwin-arm64.tar.gz",
                          "9698d533333b8caeaff8fd0bf0ae29097be3717e561eb12a6b85b02e127ecc04"),
}
TITLE = "Python cell"                        # the title of its one tool's calls (ACP `tool_call`)

# its one tool -> (kind, {its input field: Harness's}); a Python cell runs code the way a shell command does
TOOLS: dict[str, tuple[str, dict[str, str]]] = {TITLE: ("shell", {"code": "command"})}


def install(version: str = PIN) -> tuple[bool, str]:
    """The pinned release into <home>/pkg (its sha256 checked first), then its Python kernel into <home>/kernel-venv."""
    import urllib.request
    if version != PIN:
        return False, f"{LABEL} {version} is not available: Harness is tested with {PIN}"
    system, arch = helper.machine()
    if (system, arch) not in BUILDS:
        return False, f"{LABEL} is not available for this platform ({system} {arch})"
    uv = _uv()
    if not uv:
        return False, f"{LABEL} needs `uv` to build its Python kernel: it was not found"
    url, want = BUILDS[(system, arch)]
    d = home()
    tmp, pkg = d / "download.tar.gz", d / "pkg"
    try:
        d.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256()
        with urllib.request.urlopen(url, timeout=600) as r, open(tmp, "wb") as f:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != want:
            return False, f"the {LABEL} download does not match its pinned checksum"
        stage, old = d / "pkg.new", d / "pkg.old"      # `old`: the installed one, put back when this one fails
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
        stage.mkdir()
        _unpack(tmp, stage)
        if not (stage / "unharnessed" / "unharnessed").is_file():
            shutil.rmtree(stage, ignore_errors=True)
            return False, f"the {LABEL} download holds no program"
        os.chmod(stage / "unharnessed" / "unharnessed", 0o755)
        try:
            if pkg.exists():
                os.replace(pkg, old)
            os.replace(stage, pkg)
        except OSError:
            _restore(pkg, old)
            raise
    except Exception as e:  # noqa: BLE001 - offline, disk full: said
        shutil.rmtree(d / "pkg.new", ignore_errors=True)
        return False, f"could not download {LABEL} {PIN}: {type(e).__name__}: {e}"[:300]
    finally:
        tmp.unlink(missing_ok=True)
    ok, msg = _bootstrap(str(pkg / "unharnessed" / "unharnessed"), uv)
    if not ok:
        shutil.rmtree(pkg, ignore_errors=True)
        _restore(pkg, old)
        return False, msg
    shutil.rmtree(old, ignore_errors=True)
    return True, PIN


def _restore(pkg: Path, old: Path) -> None:
    """Put the installed program back (it was moved aside); never raises: the caller reports the real failure."""
    try:
        if old.exists() and not pkg.exists():
            os.replace(old, pkg)
    except OSError:
        pass


def _unpack(archive: Path, dest: Path) -> None:
    """Extract regular files and folders under `dest` only (a name outside it, a link or a device is refused)."""
    root = dest.resolve()
    with tarfile.open(archive) as t:
        for m in t.getmembers():
            target = (dest / m.name).resolve()
            if not (target == root or root in target.parents) or not (m.isfile() or m.isdir()):
                raise ValueError(f"unexpected entry in the archive: {m.name[:80]}")
        t.extractall(dest, filter="data")


def _uv() -> str | None:
    from maxxing import deps
    return deps.uv_bin()


def _bootstrap(binary: str, uv: str) -> tuple[bool, str]:
    """Build the Python kernel once, shared by every thread."""
    try:
        p = subprocess.run([binary, "--unharnessed-bootstrap"], capture_output=True, text=True, timeout=1800,
                           env=_env_base(uv))
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"{LABEL}: its Python kernel could not be built: {e}"[:800]
    if p.returncode:
        return False, (p.stderr or p.stdout or "the Python kernel could not be built").strip()[-800:]
    return True, ""


def _env_base(uv: str | None) -> dict[str, str]:
    """The environment of the program without the server's provider keys, tokens and Unharnessed/cloud settings (the
    turn's own key is added by setup()); its kernel's folder, offline mode and no tracking, `uv` on the path (the model
    installs a package with it). Its Python tool can read this environment: other secrets of the server's own
    environment are not filtered by name, as for the other engines."""
    env = {k: v for k, v in os.environ.items()
           if not k.endswith(("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD")) and not k.startswith(("UNHARNESSED_", "AWS_", "GOOGLE_", "GCLOUD_"))}
    if uv:
        env["PATH"] = f"{Path(uv).parent}:{env.get('PATH', '/usr/bin:/bin')}"
    from maxxing import deps
    env.update(deps.uv_env())                # the Python it builds its kernel on stays in Harness's tools folder
    env.update(UNHARNESSED_KERNEL_VENV=str(home() / "kernel-venv"), UNHARNESSED_OFFLINE="1", DO_NOT_TRACK="1")  # noqa: F821
    return env


def models(max_age_s: float = 3600) -> list[str]:
    """The chat's list: a provider key has no catalogue here; any `<provider>/<model>` of PROVIDERS can be typed."""
    return [DEFAULT_MODEL]


def flags(model: str) -> list[str]:
    """`--provider` and `--model` of a model `<provider>/<its id>` (`openrouter/qwen/qwen3-coder-next`); none for a
    model of a provider it does not accept (it then says which models it has)."""
    pid, _, name = model.partition("/")
    return ["--provider", PROVIDER_NAMES[pid], "--model", name] if name and pid in PROVIDER_NAMES else []


def setup(run: "helper.Run") -> dict[str, str]:
    """Per helper process: its environment (the turn's key only), its agent folder for this thread and its
    global instructions file."""
    env = _env_base(_uv())
    h = helper.thread_home(run)
    (h / "AGENTS.md").write_text(helper.instructions(run, own=False))
    env["UNHARNESSED_CODING_AGENT_DIR"] = str(h)
    pid = run.model.partition("/")[0]
    if pid in PROVIDER_NAMES:
        from maxxing import providers
        var = (providers.get(pid) or {}).get("env", "")
        if var and os.environ.get(var):
            env[var] = os.environ[var]       # the turn's key: the one variable it reads for that provider
    return env


def cleanup(run: "helper.Run") -> None:
    if run.spec.ephemeral:                   # a short call leaves nothing behind
        helper.forget_home(run)


class Turn(acp.Turn):
    """One user message run by `unharnessed --mode acp`."""

    TOOLS = TOOLS
    IMAGES = True                            # it takes pictures in a prompt (promptCapabilities.image)

    def argv(self, binary: str) -> list[str]:
        return [binary, "--mode", "acp", "--offline"] + flags(self.model)

    def on(self, up: dict) -> None:
        # it has no ACP `usage_update`: its context size rides on `session_info_update`, in its own `_meta`
        u = ((up.get("_meta") or {}).get("unharnessed") or {}).get("usage")
        if up.get("sessionUpdate") == "session_info_update" and isinstance(u, dict):
            self.context = int(u.get("tokens") or 0) or self.context
            self.window = int(u.get("window") or 0) or self.window
        super().on(up)


class Driver(helper.HelperEngine):
    """Harness's walls apply what a Policy shapes, in Sandbox mode only (helper.HelperEngine.enforces)."""
    id, label = ID, LABEL


helper.fill(globals())

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))             # noqa: F821 - given by helper.fill
