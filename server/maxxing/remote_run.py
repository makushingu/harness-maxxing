"""Run a topic's sessions on another server, over SSH (a server of Infra): the files stay there, Harness follows.

Off by default: a topic runs on another server only once its owner set it (`remote` in the topic's .maxxing.json:
{"server": <Infra server name>, "dir": <absolute folder there>, "credentials": false}; Infra -> a topic's ⋯ menu,
`maxxing infra remote`, PUT /api/infra/remote). `.maxxing.json` is out of the sessions' reach: a turn can never send
itself elsewhere.

How: the turn's process is `ssh <server> sh -c <script>` instead of the engine's program. The engine's own launch is
untouched (engines/*.launch): wrap() only rewrites the LaunchPlan it returns. The script reads the environment the
turn needs from the first lines of its stdin (never on a command line: `ps` on that server would show it), goes to
`dir` and execs the engine there; the rest of stdin and stdout is the engine's own stream, so the session works as
it does here (answers, tools, interrupt, steer). An engine runs there when its module declares how (`REMOTE`: the
program, the environment it may get, a signed-in test): only Claude Code today, a single program to install there;
the others run through Harness's own helper, which the other server lacks.

What does not go there: Harness's MCP servers (browser, devices, approvals) and its sandbox - they live on this
server -, so a topic in sandbox / ask / default mode, or a turn with rules to enforce, is refused with the reason,
never run with less protection than asked. The topic's CLAUDE.md and memory are given with the turn (that folder
has none). The Claude sign-in of this server is sent only when `credentials` is true (off: the server uses its own
`claude` sign-in); no other key of the vault ever is.
"""
from __future__ import annotations

import os
import re
import secrets as _secrets
import shlex
import subprocess
from pathlib import Path

MODES = ("bypass", "acceptEdits", "plan")
DIR_RE = re.compile(r"^/[A-Za-z0-9._/@+~=-]{0,400}$")   # an absolute folder, no shell or space trick
# MAXXING_REMOTE_PATH replaces the engine's own install folders (REMOTE["path"]; tests: "", never a real program of
# the test machine)
CONTEXT_MAX = 24_000         # characters of the topic's CLAUDE.md + memory given with a turn
CHECK_TIMEOUT = 25


class RemoteError(ValueError):
    def __init__(self, message: str, code: str = "invalid_remote"):
        super().__init__(message)
        self.code = code


# ---- the topic's setting ----------------------------------------------------------------------------------------
def setting(path: str) -> dict:
    """The topic's `remote` block as stored ({} = runs here). Agent folders run here."""
    from . import agents, workspace
    if not path or agents.is_agent_path(path):
        return {}
    try:
        raw = workspace._folder_meta(workspace.topic_dir(path)).get("remote")
    except (ValueError, OSError):
        return {}
    return raw if isinstance(raw, dict) and raw.get("server") else {}


def target(path: str) -> dict | None:
    """{server (the Infra entry), dir, credentials} of a topic that runs elsewhere, else None. A server that left
    Infra: RemoteError (the turn says it, it never runs here instead)."""
    s = setting(path)
    if not s:
        return None
    from .infra import registry
    srv = registry.get_server(str(s.get("server")))
    if srv is None:
        raise RemoteError(f"The server {s.get('server')!r} of this topic is no longer in Infra.", "unknown_server")
    d = str(s.get("dir") or "")
    if not DIR_RE.match(d):
        raise RemoteError("The folder of this topic on its server is not valid.")
    return {"server": srv, "dir": d, "credentials": s.get("credentials") is True}


def save(path: str, server: str, folder: str = "", credentials: bool = False) -> dict:
    """Set (server "" = remove) the topic's remote block. Checked: a known Infra server, an absolute folder."""
    from . import agents, workspace
    from .infra import registry
    if agents.is_agent_path(path):
        raise RemoteError("An agent runs on this server; its topic's sessions can run elsewhere.")
    if not str(path or "").strip("/"):
        raise RemoteError("Choose a topic: only a topic's sessions can run on another server.")   # setting() reads none there
    d = workspace.topic_dir(path)
    if not d.is_dir():
        raise RemoteError(f"Topic {path} not found", "not_found")
    if not server:
        with workspace._meta_lock:
            workspace._set_folder_meta(d, "remote", "")
        return {}
    if registry.get_server(server) is None:
        raise RemoteError(f"No server {server!r} in Infra (add it there first)", "unknown_server")
    folder = (folder or "").strip()
    if not DIR_RE.match(folder) or "/../" in f"{folder}/":
        raise RemoteError("The folder on the server is an absolute path (letters, digits, . _ / - only)", "invalid_dir")
    block = {"server": server, "dir": folder.rstrip("/") or "/", "credentials": bool(credentials)}
    with workspace._meta_lock:
        workspace._set_folder_meta(d, "remote", block)
    return block


def spec(engine: str) -> dict | None:
    """How `engine` runs on another server (its module's REMOTE), or None: it cannot."""
    from . import engines
    r = getattr(engines.module(engine), "REMOTE", None)
    return r if isinstance(r, dict) and r.get("program") else None


def engine_of() -> str:
    """The engine a topic's new turns start on: the active one (Settings -> Engine)."""
    from . import config, engines
    return engines.active(config.load_config())


# ---- a turn there -----------------------------------------------------------------------------------------------
def unsupported(engine: str, mode: str, *, approvals: bool, sandbox: bool, guard: bool) -> str:
    """Why a turn cannot run on the topic's server ("" = it can): what lives only on this server."""
    from . import engines
    if spec(engine) is None:
        can = ", ".join(engines.caps(e)["label"] for e in engines.ORDER if spec(e)) or "none"
        return f"{engines.caps(engine)['label']} cannot run on another server yet: only {can} does."
    if sandbox or mode == "sandbox":
        return "the topic's Sandbox mode lives on this server: choose Full access or Accept edits for a remote topic."
    if approvals or mode in ("ask", "default"):
        return "asking before actions goes through this server: choose Full access or Accept edits for a remote topic."
    if guard:
        return "the rules this turn must follow are enforced on this server only."
    if mode not in MODES:
        return f"the permission mode {mode!r} is not available on another server."
    return ""


def context(cwd: str, root: str) -> str:
    """The topic's own CLAUDE.md and memory.md, and the levels above (spawn.upper_memory): the folder on the other
    server has none of them. Read through `spawn._read_head` like every other prompt file: a FIFO named
    `memory.md` would block the turn for ever, and a link would put any file of the server in the prompt."""
    from .sessions import spawn
    parts = []
    top = Path(root or "/").resolve()
    for name in ("CLAUDE.md", "memory.md"):
        f = Path(cwd) / name
        try:
            text = spawn._read_head(f, top, CONTEXT_MAX * 4).replace("@memory.md", "").strip()   # noqa: SLF001
        except OSError:
            continue
        if text:
            parts.append(f"Contents of {f} (this topic, kept on the Harness server):\n\n{text}")
    own = "\n\n".join(parts)
    if len(own) > CONTEXT_MAX:
        own = own[:CONTEXT_MAX] + "\n[... cut]"
    upper = spawn.upper_memory(cwd, root, False)
    return "\n\n".join(x for x in (upper, own) if x)


def _env_lines(env: dict, credentials: bool, sp: dict) -> str:
    out = []
    for k, v in sorted(env.items()):
        if not (k.startswith(tuple(sp.get("env_prefixes") or ())) or k in tuple(sp.get("env_names") or ())) \
                or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", k):
            continue
        if k in tuple(sp.get("credentials") or ()) and not credentials:
            continue
        out.append(f"export {k}={shlex.quote(str(v))}")
    return "\n".join(out) + ("\n" if out else "")


def _path(sp: dict) -> str:
    pre = os.environ.get("MAXXING_REMOTE_PATH", str(sp.get("path") or ""))
    return f'export PATH="{pre}:$PATH"; ' if pre else ""


def script(folder: str, argv: list[str], mark: str, sp: dict) -> str:
    """The shell script run on the server: the environment from stdin up to `mark`, then the engine in `folder`."""
    prog = " ".join(shlex.quote(a) for a in argv)
    return ('umask 077; f=$(mktemp) || exit 97; '
            f'while IFS= read -r l; do [ "$l" = {shlex.quote(mark)} ] && break; printf "%s\\n" "$l" >> "$f"; done; '
            'set -a; . "$f"; set +a; rm -f "$f"; '
            f'{_path(sp)}cd -- {shlex.quote(folder)} || exit 96; exec {prog}')


def wrap(plan, tgt: dict, engine: str):
    """The engine's LaunchPlan, run on the topic's server: ssh with this server's minimal environment, the turn's
    environment (filtered) written first on stdin."""
    from . import config
    from .engines import contract as C
    from .infra import ssh_command
    sp = spec(engine)
    if sp is None:
        raise RemoteError(unsupported(engine, "bypass", approvals=False, sandbox=False, guard=False))
    argv = list(plan.argv)
    state = str(config.state_dir())
    if any(a.startswith(state) for a in argv[1:]):
        raise RemoteError("This turn needs a file of the Harness server (settings too large for one argument).")
    argv[0] = str(sp["program"])
    mark = "MX_ENV_END_" + _secrets.token_hex(8)
    cmd = ssh_command(tgt["server"], "sh -c " + shlex.quote(script(tgt["dir"], argv, mark, sp)))
    local = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "SSH_AUTH_SOCK") if os.environ.get(k)}
    first = _env_lines(plan.env, tgt.get("credentials") is True, sp) + mark + "\n" + (plan.first or "")
    return C.LaunchPlan(argv=cmd, env=local, cwd=plan.cwd, first=first)


def check(tgt: dict, engine: str = "") -> dict:
    """Can a turn run there? ssh, the folder, the engine's program (`--version`), and whether it is signed in there
    (when the sign-in of this server is not sent) -> {ok, version?, error?}. engine "": the active one."""
    from .engines import caps
    from .infra import ssh_command
    engine = engine or engine_of()
    sp = spec(engine)
    if sp is None:
        return {"ok": False, "error": unsupported(engine, "bypass", approvals=False, sandbox=False, guard=False)}
    label, prog = caps(engine)["label"], shlex.quote(str(sp["program"]))
    probe = (f"cd -- {shlex.quote(tgt['dir'])} || {{ echo 'MXERR folder'; exit 0; }}; " + _path(sp)
             + f"command -v {prog} >/dev/null || {{ echo 'MXERR program'; exit 0; }}; "
             f"echo \"MXVER $({prog} --version 2>/dev/null | head -1)\"; "
             "printf 'MXAUTH '; { " + str(sp.get("signed_in") or "echo yes") + "; }")
    try:
        r = subprocess.run(ssh_command(tgt["server"], "sh -c " + shlex.quote(probe)), capture_output=True, text=True,
                           timeout=CHECK_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the server did not answer within {CHECK_TIMEOUT} s"}
    except OSError as e:
        return {"ok": False, "error": f"ssh: {e}"}
    out = r.stdout or ""
    if "MXERR folder" in out:
        return {"ok": False, "error": f"no folder {tgt['dir']} on the server"}
    if "MXERR program" in out:
        return {"ok": False, "error": f"{label} is not installed on the server (`{sp['program']}` not found)"}
    m = re.search(r"MXVER (.*)", out)
    if r.returncode != 0 or not m:
        last = (r.stderr.strip().splitlines() or ["ssh failed"])[-1]
        return {"ok": False, "error": last[:300]}
    signed = "MXAUTH yes" in out
    if not signed and not tgt.get("credentials"):
        return {"ok": False, "version": m.group(1).strip(),
                "error": f"{label} is not signed in on the server (or its sign-in expired): sign in there "
                         f"(`{sp['program']}`), or send this server's sign-in"}
    return {"ok": True, "version": m.group(1).strip()}
