"""Claude Code: the default engine and the reference of the engine protocol (docs/dev/ENGINES.md).

Not a helper: the runner starts `claude -p` itself and its driver translates Claude Code's headless protocol in the
runner's process (a helper would only copy its stdin to its stdout). This module gives Claude Code the same shape as
every other engine module, so
the registry, the API (`/api/engines`) and Settings -> Engine treat it like the others:

    info(cfg, keys) -> {installed, pinned, needs}              its state for the API (its settings: engines.settings_of)

Signing in, the model list and the CLI's own updates stay where they were (`claude_auth`, `api/claude.py`,
`claude_update`): Settings -> Engine shows them in Claude Code's panel.
"""
from __future__ import annotations

# Config keys of Claude Code (Settings -> Engine, Claude Code's panel). The settings shared by every engine
# (permission_mode, protect_secrets, auto_compact_tokens, idle_compact_tokens, smart_resume_tokens) are not here.
PIN = None                                   # its own updates: claude_update (Settings -> Engine, automatic update)


def info(cfg: dict, keys: set[str]) -> dict:
    from maxxing import claude_auth
    from maxxing import engines, providers
    method = claude_auth.auth_method()[0]    # no network call
    signed = bool(method)
    via = engines.provider_of(engines.settings_of(cfg, "claude-code")["model"])
    if not method and via and providers.connected(cfg, via):
        method = via                         # no Claude account: its default model goes through another provider
    there = installed()
    return {"installed": there, "pinned": PIN, "signed_in": signed,
            "needs": [n for n, missing in (("install", not there), ("signin", not method)) if missing]}


def installed() -> bool:
    """Is there a `claude` to start? The installer may have gone on without it (another engine, a refused download):
    `maxxing deps update claude` adds it."""
    import shutil
    from maxxing.sessions import spawn
    return shutil.which(claude_bin(), path=spawn.base_env()["PATH"]) is not None


# ==== accounts (engines/accounts.py, docs/dev/ENGINES.md "Accounts") =================================================
# The live subscription credential is ONE of: the token of `claude setup-token` (secrets.json `claude_oauth_token`),
# or the `claude login` file of the config folder. Harness's precedence is token, API key, file (claude_auth); an
# API key is no subscription (capture says None). Applying an account leaves exactly one live credential: the
# token (and no key; the file stays, inert) or the file (and no token, no key). Signing in with a token already
# replaces an API key in Settings, so a switch does the same. The folder itself (transcripts, MCP servers, settings)
# is shared by every account and never touched. Claude Code renews its login IN PLACE: a turn of the previous account
# can write it back after a switch, `account_same` tells whose it is and Harness puts the active account back.
def account_capture() -> dict | None:
    from maxxing import claude_auth, config
    s = config.load_secrets()
    if s.get("claude_oauth_token"):
        return {"kind": "token", "token": str(s["claude_oauth_token"])}
    if s.get("anthropic_api_key"):
        return None
    try:
        text = claude_auth.credentials_file().read_text()
        data = _json.loads(text)
    except (OSError, ValueError, RecursionError):
        return None
    return {"kind": "file", "content": text} if isinstance(data, dict) and data.get("claudeAiOauth") else None


def account_apply(cred: dict) -> None:
    from maxxing import claude_auth, config
    from maxxing.engines import accounts
    if cred.get("kind") == "token" and cred.get("token"):
        config.set_secrets({"claude_oauth_token": cred["token"], "anthropic_api_key": None})
    elif cred.get("kind") == "file" and cred.get("content"):
        accounts.write_private(claude_auth.credentials_file(), str(cred["content"]))
        config.set_secrets({"claude_oauth_token": None, "anthropic_api_key": None})
    else:
        raise ValueError("unknown credential")
    claude_auth.forget()                              # what was seen with the other account: sign-in check, quotas
    claude_auth.limits_file().unlink(missing_ok=True)
    try:
        from maxxing import health
        health._usage.update(at=0.0, data=None)      # (this process only: the usage endpoint answer is cached 60 s)
    except Exception:  # noqa: BLE001
        pass


def _identity(cred: dict) -> tuple:
    """Whose sign-in: the person AND the organization (one person can hold a plan of their own and a seat in a team),
    else the refresh token (a file of an older Claude Code names nobody)."""
    if cred.get("kind") != "file":
        return ("token", cred["token"]) if cred.get("token") else ()
    o = _json.loads(cred["content"])["claudeAiOauth"]
    if o.get("accountUuid"):
        return "account", o["accountUuid"], o.get("organizationUuid")
    return ("refresh", o["refreshToken"]) if o.get("refreshToken") else ()


def account_same(a: dict, b: dict) -> bool:
    who = _identity(a)
    return bool(who) and who == _identity(b)


def account_clear() -> None:
    """The last account was removed: sign out (token, key and the `claude login` file)."""
    from maxxing import claude_auth, config
    config.set_secrets({"claude_oauth_token": None, "anthropic_api_key": None})
    claude_auth.credentials_file().unlink(missing_ok=True)
    claude_auth.forget()
    claude_auth.limits_file().unlink(missing_ok=True)


# ==== the driver (docs/dev/ENGINES.md) ===============================================================================
# Claude Code is driven from the runner's own process: `launch` gives the `claude -p` command, `ClaudeStream`
# translates its stream-json lines into Harness events, `encode_*` write its control lines. `legacy_events` reads
# the journals written before Harness stored its own events (raw stream-json lines).
import json as _json        # noqa: E402
import math as _math        # noqa: E402
import os as _os            # noqa: E402
import re as _re            # noqa: E402

from maxxing.engines import contract as C   # noqa: E402

ID, LABEL = "claude-code", "Claude Code"
SUBSCRIPTION = {"id": "claude", "label": "Claude subscription", "quota": "claude", "url": "https://claude.ai"}
PROVIDERS = ("openrouter",)                  # key providers it accepts (providers.KEY_PROVIDERS)
FALLBACK_MODELS = (("claude-opus-5-5", "Opus 5.5"), ("claude-sonnet-5-5", "Sonnet 5.5"),
                   ("claude-haiku-5-5", "Haiku 5.5"))   # offered when its list of models cannot be read
REVIEW_MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5"}   # memory review: an alias -> a pinned id
DROPS_CREDENTIALS = ()                       # its CLI reads no other vendor's key: the session's environment is kept
CREDENTIAL_ENV = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")   # its sign-in: no other engine gets it
# A topic run on another server over SSH (maxxing/remote_run.py): the program to start there, the environment of the
# turn it may get (credentials only when the owner sends them), where it is installed besides PATH, and a shell test
# that prints `yes` when it is signed in there (`claude auth status` exits 1 when signed out: its JSON decides; an
# older CLI without it: a credentials file or a token in the environment).
REMOTE = {
    "program": "claude",
    "env_prefixes": ("CLAUDE_CODE_", "ANTHROPIC_"),
    "env_names": ("IS_SANDBOX", "BASH_MAX_OUTPUT_LENGTH", "DISABLE_AUTOUPDATER", "DISABLE_TELEMETRY"),
    "credentials": CREDENTIAL_ENV,
    "path": "$HOME/.local/bin:$HOME/.claude/local:$HOME/.npm-global/bin:/usr/local/bin",
    "signed_in": ("a=$(claude auth status 2>/dev/null); "
                  "case \"$a\" in *'\"loggedIn\": true'*|*'\"loggedIn\":true'*) echo yes;; *'\"loggedIn\"'*) echo no;; "
                  "*) if [ -s \"$HOME/.claude/.credentials.json\" ] || "
                  "[ -n \"$CLAUDE_CODE_OAUTH_TOKEN$ANTHROPIC_API_KEY\" ]; then echo yes; else echo no; fi;; esac"),
}


def secret_paths(home: Path) -> list[Path]:
    """Its sign-in and what it keeps of every session (transcripts, history, copies of edited files): never read by
    a sandboxed agent, whatever the engine of its turn (agent_guard.secret_paths)."""
    from maxxing import config
    own = config.claude_dir()
    return [home / ".claude" / ".credentials.json", home / ".claude.json", own / ".credentials.json",
            own / "projects", home / ".claude" / "projects", own / "history.jsonl",
            own / "file-history", home / ".claude" / "file-history"]


def mcp_store():
    """Harness's MCP store (engines.mcp_store): the list Claude Code keeps, its OAuth sign-ins."""
    from maxxing.engines import claude_mcp
    return claude_mcp


def through_provider(provider: dict, key: str, name: str) -> dict:
    """The environment that sends Claude Code through a provider's Anthropic-compatible API ({} = it has none)."""
    if not provider.get("anthropic"):
        return {}
    return {"ANTHROPIC_BASE_URL": provider["anthropic"], "ANTHROPIC_AUTH_TOKEN": key, "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_OAUTH_TOKEN": "",
            # its own background calls (titles, summaries) ask for its small model by name
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": name, "ANTHROPIC_DEFAULT_SONNET_MODEL": name,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": name, "ANTHROPIC_SMALL_FAST_MODEL": name}


# What Harness supports with this engine today (the keys: engines/__init__.py; docs/dev/ENGINES.md section 3)
CAPS: dict = {
    "vendor": "Anthropic", "status": "ready", "rules": "native", "auth": ["subscription", "api_key"], "resume": True, "steer":
    True, "inject": True, "aside": True, "plan_mode": True, "approvals": True, "modes": ["bypass",
    "acceptEdits", "default", "plan", "sandbox", "ask"], "sandbox": "native", "memory": "native", "skills":
    True, "mcp": True, "cost": "reported", "quotas": True, "effort": ["low", "medium", "high", "xhigh", "max"],
    "models": "default", "images": True, "thinking": True, "agents": True, "oneshot": True,
    "via": ["openrouter"],
    "subagents": True, "ask_user": True, "voice": True,
}

# ---- the process: executable, environment, flags that belong to Claude Code only ----------------------------------
TUNING_ENV = ("CLAUDE_CODE_EFFORT_LEVEL", "MAX_THINKING_TOKENS", "CLAUDE_CODE_PROMPT_CACHE_TTL",
              "CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL", "CLAUDE_CODE_SUBAGENT_EFFORT", "FORCE_PROMPT_CACHING_5M",
              "ENABLE_PROMPT_CACHING_1H", "DISABLE_PROMPT_CACHING", "ENABLE_TOOL_SEARCH",
              "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS", "BASH_MAX_OUTPUT_LENGTH",
              "CLAUDE_CODE_AUTO_COMPACT_WINDOW", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")  # never secrets: shown in `ps`
# What the runner unit receives besides the generic names (engines.forwarded_env)
FORWARDED_ENV = ("MAXXING_CLAUDE_BIN", "FAKE_CLAUDE_DIR") + TUNING_ENV
# Characters of a Bash command's output Claude keeps (Claude Code's own default is 30 000): every byte stays in the
# conversation and is re-sent on each later call; the end of a longer output is cut, Claude sees it was cut.
BASH_OUTPUT_MAX = 15000
# Claude Code's own compaction inside a turn (between tool calls): it starts about 43k tokens below the window it is
# given (measured with a 100k window: compacted at ~57k), so the window is the session threshold + this margin - a
# long turn is summarized near `auto_compact_tokens` too, instead of growing up to ~1M.
COMPACT_WINDOW_MARGIN = 45000
COMPACT_WINDOW_MIN, COMPACT_WINDOW_MAX = 100000, 1000000     # the range Claude Code accepts
# `claude_quiet_start`: no update check, telemetry or feature-flag fetch at start - measured 0.87 -> 0.52 s to the
# first event, and ~900 fewer prompt tokens per call; the 1-hour prompt cache of subscriptions is unchanged.
QUIET_START_ENV = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"


def claude_bin() -> str:
    """Claude executable: MAXXING_CLAUDE_BIN, else `claude` resolved on the fixed PATH."""
    import shutil
    from maxxing.sessions import spawn
    explicit = _os.environ.get("MAXXING_CLAUDE_BIN")
    if explicit:
        return explicit
    return shutil.which("claude", path=spawn.base_env()["PATH"]) or "claude"


def config_env(env: dict | None = None) -> dict[str, str]:
    """`CLAUDE_CONFIG_DIR` when Harness has Claude Code's folder of its own (config `claude_dir`), else nothing."""
    from maxxing import config
    own = config.load_config().get("claude_dir")
    if env is not None and own:
        env["CLAUDE_CONFIG_DIR"] = own
    return {"CLAUDE_CONFIG_DIR": own} if own else {}


def credentials_env(secrets: dict | None = None) -> dict[str, str]:
    """The Claude credentials stored in secrets.json (Settings -> Keys / sign-in with a token)."""
    from maxxing import config
    s = secrets if secrets is not None else config.load_secrets()
    out = {}
    if s.get("claude_oauth_token"):
        out["CLAUDE_CODE_OAUTH_TOKEN"] = str(s["claude_oauth_token"])
    if s.get("anthropic_api_key"):
        out["ANTHROPIC_API_KEY"] = str(s["anthropic_api_key"])
    return out


def account_env(secrets: dict | None = None) -> dict[str, str]:
    """Claude's own folder and credentials: what a script calling `claude -p` needs besides the generic environment."""
    return {**config_env(), **credentials_env(secrets)}


def permission_args(mode: str) -> tuple[list[str], dict[str, str]]:
    """CLI flags + env for a permission mode (bypass | sandbox | acceptEdits | default | ask). `ask` = default + the
    approval tool (runner.approval_config): what is not pre-allowed waits for the user's Allow / Deny instead of being
    refused. `sandbox` = acceptEdits + Claude Code's sandbox around the topic (agent_guard.topic_policy) + the
    approval tool for what leaves it."""
    if mode in ("acceptEdits", "sandbox"):
        return ["--permission-mode", "acceptEdits"], {}
    if mode in ("default", "ask"):
        return ["--permission-mode", "default"], {}
    if mode == "plan":                                       # read-only: explore, then propose a plan
        return ["--permission-mode", "plan"], {}
    env = {"IS_SANDBOX": "1"} if _os.geteuid() == 0 else {}  # bypass refuses root otherwise
    return ["--dangerously-skip-permissions"], env


# Claude Code sends subagents to the background by default: the turn ends, then waits for a notification to carry on
# (slower, and in Harness 91 % of the agents went there). Unless `background_agents` is on, each turn asks for
# foreground agents - several in one message still run in parallel - and keeps background ones for when the user
# asks for them.
FOREGROUND_AGENTS = ("Subagents (Agent tool): run them in the foreground, always passing run_in_background: false, "
                     "unless the user explicitly asks for a background agent. To run several at once, put several "
                     "Agent calls in the same message: they run in parallel and their results come back in this turn.")


def compact_window_env(limit: int | None) -> int | None:
    """CLAUDE_CODE_AUTO_COMPACT_WINDOW for a session's `auto_compact_tokens` (None: automatic compaction is off)."""
    if not limit or limit <= 0:
        return None
    return max(COMPACT_WINDOW_MIN, min(COMPACT_WINDOW_MAX, max(limit, 100000) + COMPACT_WINDOW_MARGIN))


# Claude Code lists every skill (name + description) in each prompt within 1% of the context window (x4 characters):
# 8,000 on a 200k model, where its own skills already take ~6,000 and those of Harness lose their description (picked
# 13 times in 16 instead of 16, bench of 30/11). 3% fits them all; it is a ceiling, a listing costs only its length.
SKILL_LISTING_FRACTION = 0.03
SKILL_LISTING_MAX = 0.2                     # above: the list would crowd out the conversation, Claude Code's own is used


def skill_listing_fraction(cfg: dict) -> float:
    """The `skillListingBudgetFraction` of the turns: config `skill_listing_fraction` (0 = Claude Code's own), unless
    the user's ~/.claude/settings.json sets it (theirs wins)."""
    raw = cfg.get("skill_listing_fraction", SKILL_LISTING_FRACTION)
    try:                                    # true is not a number here (float(True) = the whole context)
        frac = SKILL_LISTING_FRACTION if isinstance(raw, bool) else float(raw or 0)
    except (TypeError, ValueError, OverflowError):
        frac = SKILL_LISTING_FRACTION
    if not 0 < frac <= SKILL_LISTING_MAX:
        return 0
    try:
        from maxxing import config
        if "skillListingBudgetFraction" in _json.loads((config.claude_dir() / "settings.json").read_text()):
            return 0
    except (OSError, ValueError, TypeError, RecursionError):  # a settings.json nested too deep: read every turn
        pass
    return frac


def turn_settings(policy: C.Policy, cfg: dict) -> dict:
    """The `--settings` object of a turn: its policy, and the share of the context given to the skill listing."""
    s = policy_settings(policy)
    frac = skill_listing_fraction(cfg)
    if frac:
        s["skillListingBudgetFraction"] = frac
    return s


def settings_args(settings: dict) -> list[str]:
    """`--settings` for a turn of Claude Code (policy_settings). One flag only."""
    text = _json.dumps(settings, separators=(",", ":"))
    if len(text.encode()) <= SETTINGS_INLINE_MAX:
        return ["--settings", text]
    return ["--settings", str(_settings_file(text))]


# one argument of a command line is at most 128 KiB (MAX_ARG_STRLEN): a larger `--settings` (an agent's sandbox in a
# home folder of thousands of entries) goes in a file, named by its content (the same turn settings, the same file)
SETTINGS_INLINE_MAX = 64 * 1024


def _settings_file(text: str):
    import hashlib
    import threading
    import time
    from pathlib import Path
    from maxxing import config
    d = config.state_dir("settings")
    p = d / f"{hashlib.sha256(text.encode()).hexdigest()[:32]}.json"
    try:
        _os.utime(p)                                # in use again
        return p
    except FileNotFoundError:                       # new, or just removed by another turn's clean-up: written again
        pass
    now = time.time()
    for old in d.glob("*.json"):                    # a week unused: gone (a running turn read its file at start)
        try:
            if old != p and now - old.stat().st_mtime > 7 * 86400:
                old.unlink()
        except OSError:
            pass
    tmp = d / f".{p.name}.{_os.getpid()}.{threading.get_ident()}"
    fd = _os.open(tmp, _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
    with _os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    _os.replace(tmp, p)
    return p


def claude_env(extra: dict | None = None, permission_mode: str = "bypass", keys: list[str] | None = None,
               path: str | None = "") -> dict[str, str]:
    """The environment of a `claude` process. `path`: the topic of the turn, for the vault keys limited to some topics
    (spawn.vault_env)."""
    from maxxing import config
    from maxxing.sessions import spawn
    env = spawn.base_env()
    config_env(env)
    cfg = config.load_config()
    env.setdefault("BASH_MAX_OUTPUT_LENGTH", str(BASH_OUTPUT_MAX))
    if cfg.get("claude_quiet_start", True):
        env.setdefault(QUIET_START_ENV, "1")
    env.update(spawn.vault_env(keys=keys, path=path))
    env.update(credentials_env())
    env.update(permission_args(permission_mode)[1])
    env.update({str(k): str(v) for k, v in (extra or {}).items() if spawn.ENV_NAME_RE.match(str(k))})
    return env


def project_slug(cwd) -> str:
    """The folder name Claude Code gives a working directory under ~/.claude/projects/."""
    return _re.sub(r"[^A-Za-z0-9-]", "-", str(cwd))


def includes_approved(cwd) -> bool:
    """Has the user approved, in this folder, the CLAUDE.md imports from outside it? (`.claude.json`)"""
    from pathlib import Path
    from maxxing.sessions import spawn
    env = spawn.base_env()
    config_env(env)
    own = env.get("CLAUDE_CONFIG_DIR")
    try:
        f = Path(own) / ".claude.json" if own else Path(env.get("HOME") or Path.home()) / ".claude.json"
        d = _json.loads(f.read_text(encoding="utf-8"))
        return bool(d["projects"][str(cwd)].get("hasClaudeMdExternalIncludesApproved"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False

# Claude Code's tools -> what they do (contract.TOOL_KINDS). A tool not listed is "other" (`mcp__*`: "mcp").
TOOL_KIND = {
    "Bash": "shell", "BashOutput": "shell", "KillShell": "shell", "KillBash": "shell",
    "Read": "read", "NotebookRead": "read",
    "Write": "write", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit",
    "Grep": "search", "Glob": "search", "LS": "search",
    "WebFetch": "fetch", "WebSearch": "web_search",
    "Task": "subagent", "Agent": "subagent",
    "TodoWrite": "todo", "Skill": "skill",
    "ExitPlanMode": "plan", "EnterPlanMode": "plan", "AskUserQuestion": "ask_user",
}
TASK_KINDS = {"local_agent": "agent", "local_bash": "shell"}
TASK_STATES = {"completed": "completed", "failed": "failed", "stopped": "stopped", "killed": "stopped"}
TASK_ENDED = ("completed", "failed", "killed", "stopped", "cancelled", "error")


THREAD_LOST = _re.compile(r"no conversation found|no rollout found|session .{0,80}not found|no such session|"
                          r"invalid session|could not resume|failed to resume", _re.I)
THREAD_EXISTS = _re.compile(r"session id .{0,80} is already in use", _re.I)


def tool_kind(name: str) -> str:
    return "mcp" if name.startswith("mcp__") else TOOL_KIND.get(name, "other")


def mcp_server(name: str) -> str:
    """`mcp__<server>__<tool>` -> `<server>` ("" for another tool)."""
    return name[5:].split("__", 1)[0] if name.startswith("mcp__") else ""


def tool_summary(name: str, inp: dict) -> str:
    """One line for a tool call of Claude Code ("Read src/app.py", "Bash: ls -la")."""
    g = inp.get
    if name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "NotebookRead"):
        return f"{name} {C.short(g('file_path') or g('notebook_path') or g('path') or '')}".strip()
    if name == "Bash":
        return C.short(f"Bash: {g('command') or ''}")
    if name in ("Grep", "Glob"):
        return C.short(f"{name} '{g('pattern') or ''}'" + (f" in {g('path')}" if g("path") else ""))
    if name in ("WebFetch", "WebSearch"):
        return C.short(f"{name} {g('url') or g('query') or ''}")
    if name in ("Task", "Agent"):
        return C.short(f"{name}: {g('description') or g('subagent_type') or ''}")
    if name == "TodoWrite":
        return f"TodoWrite ({len(g('todos')) if isinstance(g('todos'), list) else 0} items)"
    if name == "Skill":
        return C.short(f"Skill {g('skill') or g('name') or ''}")
    if name.startswith("mcp__"):
        return C.short(name.split("__", 2)[-1] + " (" + name.split("__")[1] + ")")
    for k in ("description", "command", "file_path", "path", "url", "query", "prompt"):
        if g(k):
            return C.short(f"{name}: {_os.path.basename(str(g(k))) if k.endswith('path') else g(k)}")
    return name


def _tool_use(b: dict, sub: bool = False) -> dict:
    from maxxing.sessions import clip
    name = str(b.get("name") or "")
    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
    kind = tool_kind(name)
    text = tool_summary(name, inp)
    target = inp.get("file_path") or inp.get("notebook_path")
    paths = [target] if kind in C.WRITE_KINDS and isinstance(target, str) and target else []
    if b.get("mx_clipped"):                              # an old journal: clipped when it was written
        lines = b.get("mx_lines")
        if not isinstance(lines, dict):                  # only an edit of `edits` was cut: no line counts, but
            lines = {}                                   # clipped all the same - C.tool_use must not cut it again
    else:
        inp, lines = clip.clipped_input(inp)
    return C.tool_use(b.get("id") or "", name, kind, inp, server=mcp_server(name), paths=paths, summary_text=text,
                      input_lines=lines if isinstance(lines, dict) else None, sub=sub)


def _result_text(c) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for b in c:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(b.get("text") or "")
                elif b.get("type") == "image":
                    parts.append("[image]")
            elif isinstance(b, str):
                parts.append(b)
        return "\n".join(parts)
    return "" if c is None else _json.dumps(c, ensure_ascii=False)


def _task(ev: dict, sub: str) -> list[dict]:
    """task_started / task_progress / task_updated / task_notification -> a partial `task` event (only the fields
    the line carries). Commands are tasks too (foreground ones included: one may be moved to the background)."""
    tid = ev.get("task_id")
    if not isinstance(tid, str) or not tid:
        return []
    out = C.ev("task", id=tid)
    if ev.get("owned_by_subagent"):                      # a sub-agent's own: followed by the runner, never shown
        out["sub"] = True
    if isinstance(ev.get("tool_use_id"), str) and ev["tool_use_id"]:
        out["tool_use_id"] = ev["tool_use_id"]
    usage = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
    for k, key in (("total_tokens", "tokens"), ("tool_uses", "tools"), ("duration_ms", "duration_ms")):
        if isinstance(usage.get(k), (int, float)):
            out[key] = int(usage[k])
    if sub == "task_started":
        out.update(state="running", kind=TASK_KINDS.get(ev.get("task_type"), "other"),
                   background=bool(ev.get("is_backgrounded")), description=C.short(ev.get("description"), 200))
        if ev.get("subagent_type"):
            out["agent_type"] = str(ev["subagent_type"])
    elif sub == "task_progress":
        out["state"] = "running"
        if ev.get("description"):
            out["activity"] = C.short(ev["description"])
        if ev.get("last_tool_name"):
            out["last_tool"] = str(ev["last_tool_name"])
    elif sub == "task_updated":
        patch = ev.get("patch") if isinstance(ev.get("patch"), dict) else {}
        status = patch.get("status")
        if status in TASK_STATES:
            out["state"] = TASK_STATES[status]
        elif status == "running":
            out["state"] = "running"
        elif isinstance(status, str) and status in TASK_ENDED:    # cancelled, error: over, shown as stopped
            out["state"] = "stopped"
        if isinstance(patch.get("is_backgrounded"), bool):
            out["background"] = patch["is_backgrounded"]
        if "state" not in out and "background" not in out:        # nothing shown changed
            return []
    elif sub == "task_notification":
        out["state"] = TASK_STATES.get(ev.get("status"), "completed")
        if ev.get("summary"):
            out["summary"] = C.clip_text(str(ev["summary"]).strip())
    else:
        return []
    return [out]


def _system(ev: dict) -> list[dict]:
    sub = ev.get("subtype")
    if sub == "init":
        out = C.ev("init", model=str(ev.get("model") or ""), cwd=str(ev.get("cwd") or ""),
                   engine=str(ev.get("engine") or ID))
        if ev.get("mx_same_proc"):                       # an old journal
            out["same"] = True
        servers = ev.get("mcp_servers")
        if isinstance(servers, list):                    # for the runner (mcp_auto): never stored
            out["_connectors"] = [s["name"] for s in servers if isinstance(s, dict) and isinstance(s.get("name"), str)
                                  and (s["name"].startswith("claude.ai ") or s.get("source") == "claudeai")]
        return [out]
    if sub == "compact_boundary":
        return [C.ev("note", text="Harness compacted its context automatically.", level="info")]
    if sub == "status" and ev.get("status") == "compacting":    # the start: a summary that may take a minute
        return [C.ev("note", text="Harness is compacting its context…", level="info", compacting=True)]
    if sub == "status" and (ev.get("compact_result") == "failed" or ev.get("compact_error")):
        why = str(ev.get("compact_error") or "").strip()[:300]
        return [C.ev("note", text="Compaction failed" + (f": {why}" if why else "."), level="warn")]
    if sub == "background_tasks_changed" and isinstance(ev.get("tasks"), list):
        return [C.ev("tasks", running=[str(x.get("task_id")) for x in ev["tasks"] if isinstance(x, dict)])]
    if isinstance(sub, str) and sub.startswith("task_"):
        return _task(ev, sub)
    if sub == "api_retry":
        return [C.ev("note", level="warn",
                     text=f"API retry {ev.get('attempt')}/{ev.get('max_retries')}: {ev.get('error') or ''}".strip())]
    return []


def _assistant(ev: dict, seen: set | None) -> list[dict]:
    out = []
    # Written by Claude Code in place of an answer when the API refused the call: `error` says why
    # (rate_limit, server_error, authentication_failed...). The page shows it as the end of the turn.
    refused = {"error": str(ev["error"])[:60]} if ev.get("error") else {}
    msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
    out.extend(_usage(msg, seen))                        # first: what follows (up to the next usage) belongs to this call
    for b in msg.get("content") or []:
        if not isinstance(b, dict):
            continue
        bt = b.get("type")
        if bt == "text" and (b.get("text") or "").strip():
            out.append(C.ev("assistant", text=b["text"], **refused))
        elif bt == "thinking" and (b.get("thinking") or "").strip():
            out.append(C.ev("thinking", text=b["thinking"]))
        elif bt == "tool_use":
            out.append(_tool_use(b))
    return out


def _usage(msg: dict, seen: set | None, sub: bool = False) -> list[dict]:
    """The `usage` event of a message of the model (a sub-agent's too: its tokens are spent all the same)."""
    u = msg.get("usage")
    model = str(msg.get("model") or "")
    out = []
    if seen is not None and isinstance(u, dict) and u and model and not model.startswith("<"):
        mid = str(msg.get("id") or "")
        if not mid or mid not in seen:                   # one message comes as several lines, each with its usage
            if mid:
                seen.add(mid)
            out.append(C.ev("usage", model=model, **C.usage(u.get("input_tokens"), u.get("output_tokens"),
                                                             u.get("cache_read_input_tokens"),
                                                             u.get("cache_creation_input_tokens")),
                            **({"id": mid} if mid else {}), **({"sub": True} if sub else {})))
    return out


def _user(ev: dict) -> list[dict]:
    if ev.get("isSynthetic"):
        return []
    content = (ev.get("message") or {}).get("content") if isinstance(ev.get("message"), dict) else None
    out = []
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_result":
            out.append(C.ev("tool_result", tool_use_id=str(b.get("tool_use_id") or ""),
                            text=C.clip_text(_result_text(b.get("content"))), is_error=bool(b.get("is_error"))))
    return out


def _usd(x: float) -> str:
    """A budget cap as Claude Code gets it: cents, or four decimals when a thread's running total sits above the cents
    (a scheduled job's cap)."""
    return f"{x:.2f}" if abs(x * 100 - round(x * 100)) < 1e-6 else f"{x:.4f}"


def _result(ev: dict) -> dict:
    u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
    mu = {k: v for k, v in (ev.get("modelUsage") if isinstance(ev.get("modelUsage"), dict) else {}).items()
          if isinstance(v, dict)}
    model = max(mu, key=lambda k: float(mu[k].get("costUSD") or 0)) if mu else ""
    ok = not ev.get("is_error") and ev.get("subtype", "success") == "success"
    windows = {}
    for k, v in mu.items():
        try:
            if int(v.get("contextWindow") or 0) > 0:
                windows[k] = int(v["contextWindow"])
        except (TypeError, ValueError):
            pass
    out = C.result(
        ok, stop_reason="done" if ok else "budget" if ev.get("subtype") == "error_max_budget_usd" else "error",
        thread_cost_total=ev.get("total_cost_usd") if ev.get("total_cost_usd") is not None else None,
        usage=C.usage(u.get("input_tokens"), u.get("output_tokens"), u.get("cache_read_input_tokens"),
                      u.get("cache_creation_input_tokens")),
        model=model, duration_ms=ev.get("duration_ms"), context_window=windows.get(model),
        final_text=ev["result"] if isinstance(ev.get("result"), str) else "",
        errors=ev.get("errors") if isinstance(ev.get("errors"), list) else (),
        windows=windows, expires_at=ev.get("credential_expires_at"), ttft_ms=ev.get("ttft_ms"),
        num_turns=ev.get("num_turns") if isinstance(ev.get("num_turns"), int) else None,
        auto=(ev.get("origin") or {}).get("kind") == "task-notification" if isinstance(ev.get("origin"), dict) else None)
    if ev.get("mx_turn_cost") is not None:               # an old journal: the turn's own cost, written by the runner
        cost = float(ev["mx_turn_cost"])
        out["cost_usd"] = round(cost, 6) if _math.isfinite(cost) else 0.0
    return out


def translate(ev: dict, seen: set | None = None) -> list[dict]:
    """One stream-json object of Claude Code -> Harness events. `seen`: the message ids whose usage was given (one
    set per process; None = no `usage` events, for the stateless reading of an old journal)."""
    t = ev.get("type")
    if ev.get("parent_tool_use_id"):                     # inside a sub-agent: only what it calls matters
        if seen is None or t not in ("assistant", "user"):
            return []
        if t == "user":                                  # (marked `sub`: read by the trace, never stored by the runner)
            return [{**e, "sub": True} for e in _user(ev)]
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
        return _usage(msg, seen, sub=True) + [_tool_use(b, sub=True) for b in msg.get("content") or []
                                              if isinstance(b, dict) and b.get("type") == "tool_use"]
    if t == "system":
        return _system(ev)
    if t == "assistant":
        return _assistant(ev, seen)
    if t == "user":
        return _user(ev)
    if t == "result":
        return [_result(ev)]
    if t == "rate_limit_event":
        return [C.ev("limits", info=ev.get("rate_limit_info"))]
    if t == "control_request":
        req = ev.get("request") if isinstance(ev.get("request"), dict) else {}
        if req.get("subtype") == "can_use_tool" and isinstance(ev.get("request_id"), str):
            name = str(req.get("tool_name") or "")
            return [C.ev("ask", id=ev["request_id"], tool=name, kind=tool_kind(name),
                         input=req.get("input") if isinstance(req.get("input"), dict) else {},
                         **({"tool_use_id": req["tool_use_id"]} if req.get("tool_use_id") else {}))]
    return []


def legacy_events(ev: dict) -> list[dict]:
    """A line of a journal written before Harness stored its own events (raw stream-json, clipped, with the runner's
    `mx_*` keys) -> the events it would be today. Stateless: no `usage`, nothing transient."""
    return [e for e in translate(ev) if e["type"] in C.SERVED and not e.get("sub")]


# ---- policy and tool rules -> Claude Code's own (`--settings`, `--allowedTools`) ------------------------------------
KIND_TOOLS = {"shell": ("Bash",), "read": ("Read",), "write": ("Write",), "edit": ("Edit",), "search": ("Grep", "Glob"),
              "fetch": ("WebFetch",), "web_search": ("WebSearch",), "subagent": ("Agent",), "todo": ("TodoWrite",),
              "skill": ("Skill",), "plan": ("ExitPlanMode",), "ask_user": ("AskUserQuestion",)}


def native_rules(rule: str) -> list[str]:
    """A tool rule (engines/rules.py) in Claude Code's syntax. A path pattern is absolute there with a second
    slash (`Read(//etc/passwd)`); a rule already in Claude Code's words is given as it is."""
    from maxxing.engines import rules
    kind, arg, native = rules.parse(rule)
    if native or not kind:
        return [rule] if rule else []
    if kind == "mcp":
        srv, _, tool = arg.partition("/")
        return [f"mcp__{srv}__{tool}" if tool else f"mcp__{srv}"] if srv else []
    if kind in ("read", "write", "edit") and arg.startswith("/"):
        arg = "/" + arg
    return [f"{t}({arg})" if arg else t for t in KIND_TOOLS.get(kind, ())]


def _native_all(rules_: list[str]) -> list[str]:
    out: list[str] = []
    for r in rules_ or []:
        out += [x for x in native_rules(r) if x not in out]
    return out


def policy_settings(p: C.Policy) -> dict:
    """A Policy as Claude Code's settings object (`--settings`): its sandbox, its permission rules, the hook that
    checks an agent's own rules before each tool call."""
    s: dict = {}
    if p.walled:
        s["sandbox"] = {"enabled": True, "allowUnsandboxedCommands": bool(p.retry_outside), "failIfUnavailable": True,
                        "autoAllowBashIfSandboxed": bool(p.auto_shell),
                        "excludedCommands": [f"{c}:*" for c in p.outside],
                        "filesystem": {"denyRead": list(p.hidden), "allowRead": list(p.read),
                                       "allowWrite": list(p.write), "denyWrite": list(p.read_only)}}
        if p.network is not None:
            s["sandbox"]["network"] = {"allowedDomains": list(p.network)}
    s["permissions"] = {"deny": _native_all(p.deny)}
    if p.allow:
        s["permissions"]["allow"] = _native_all(p.allow)
    if p.guard:
        from maxxing import agent_guard
        s["hooks"] = {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command",
                                                                 "command": agent_guard.hook_command(p.guard)}]}]}
    return s


# ---- old journals: raw lines told apart on their text ---------------------------------------------------------------
# a sub-agent line (top-level parent_tool_use_id, a non-empty string) gives no event: recognised on the text so its
# often large tool results are not parsed for nothing (read_back over a long foreground agent)
_PARENT = _re.compile(r'"parent_tool_use_id"\s*:\s*"[^"]')
_JSON_STR = _re.compile(r'"(?:[^"\\]|\\.)*"')
_WINDOW_RE = _re.compile(rb'"(claude-[a-z0-9.-]+)"\s*:\s*\{[^{}]*?"contextWindow"\s*:\s*(\d+)')


def legacy_skip(line: str) -> bool:
    """A raw line of an old journal that gives no event: true only when it would be dropped as sub-agent internals: the last parent_tool_use_id key holds
    a non-empty string at the top level (what follows it closes exactly one object) and the line is not an mx_* one.
    Anything unsure goes through the full parse."""
    if '"parent_tool_use_id"' not in line:
        return False
    m = None
    for m in _PARENT.finditer(line, max(0, len(line) - 4096)):
        pass
    if m is None:
        return False
    if '"parent_tool_use_id"' in line[m.end():]:                # a later duplicate key (null?) is the one json keeps
        return False
    rest = _JSON_STR.sub("", line[m.end() - 2:])               # from the value's opening quote, strings removed
    if rest.count("{") + rest.count("[") - rest.count("}") - rest.count("]") != -1:
        return False
    if not rest.rstrip().endswith("}"):
        return False
    return True



def legacy_windows(raw: bytes) -> dict[str, int]:
    """{model: context window} said in the raw results of an old journal (`modelUsage[..].contextWindow`)."""
    return {k.decode(): int(v) for k, v in _WINDOW_RE.findall(raw)}


# ---- its messages when a turn fails -----------------------------------------------------------------------------------
import datetime as _dt                       # noqa: E402
from zoneinfo import ZoneInfo as _ZoneInfo   # noqa: E402

LIMIT_RESET_GRACE_S = 900                # "resets 4pm" read at 4:05pm: that reset, not tomorrow's
# Claude Code's own usage-limit message, at the start of a line (an answer quoting another service's "rate limit" is
# not one): "Claude AI usage limit reached|<epoch>", "You've hit your limit · resets 4pm", "5-hour limit reached ∙ …"
_LIMIT_RE = _re.compile(r"^\W*(?:claude ai usage limit reached|you(?:'|’)ve hit your (?:[\w-]+ )?limit"
                       r"|(?:5-hour|session|weekly|opus|sonnet|usage) limit reached)", _re.I | _re.M)
# An answer that is Claude Code's API error: "API Error: 529 {…overloaded_error…}", "API Error: Connection error."
_API_ERROR_RE = _re.compile(
    r"^\W*API Error:?\s*(?:5\d\d|429|overloaded|connection|request timed out|fetch failed|terminated)"
    r"|overloaded_error|\"type\":\s*\"api_error\"|rate_limit_error", _re.I | _re.M)
_EPOCH_RE = _re.compile(r"limit reached\|(\d{10})")
# "You've hit your session limit · resets 4pm (UTC)", "resets 4:30pm", "resets 4am (Europe/Paris)"
_RESETS_RE = _re.compile(r"\bresets\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?(?:\s*\(([^)\s]{1,40})\))?", _re.I)




def failure_kind(text: str, error: str = "") -> str | None:
    """"limit" (its usage-limit message) / "transient" (an API error) / None. Read from the turn's own error and from
    an answer shaped like those messages only; only the end of a long answer is read (the error comes last)."""
    tail = text if len(text) <= 2000 else text[-1000:]
    if _LIMIT_RE.search(error) or _LIMIT_RE.search(tail):
        return "limit"
    if C.TRANSIENT_ERROR.search(error) or _API_ERROR_RE.search(tail):
        return "transient"
    return None


def limit_reset(text: str, now: float) -> float | None:
    """The time in an old-style answer ("…limit reached|<epoch>"), else the reset of a full window among the limits
    last reported, else the time in the message ("resets 4pm (UTC)", text_reset). None = unknown."""
    m = _EPOCH_RE.search(text or "")
    if m and float(m.group(1)) > now:
        return float(m.group(1))
    try:
        from maxxing import claude_auth
        lim = claude_auth.limits(now) or {}
    except Exception:  # noqa: BLE001
        lim = {}
    full = [w["resets_at"] for w in (lim.get("five_hour"), lim.get("seven_day"))
            if isinstance(w, dict) and isinstance(w.get("resets_at"), (int, float)) and w["resets_at"] > now
            and (w.get("pct") or 0) >= 99.5]
    return max(full) if full else text_reset(text, now)


def text_reset(text: str, now: float) -> float | None:
    """The reset time said in Claude Code's message ("resets 4pm (UTC)", "resets 4:30pm", "resets 4am"): the next
    time it is that hour in the zone given (UTC when none or unknown), or one that passed less than
    LIMIT_RESET_GRACE_S ago (the message was read a moment after the reset). None = no such time."""
    m = None
    for m in _RESETS_RE.finditer((text or "")[-2000:]):
        pass                                           # the last one: the error comes last
    if m is None:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    hour = hour % 12 + (12 if m.group(3).lower() == "p" else 0)
    try:
        zone = _ZoneInfo(m.group(4)) if m.group(4) else _ZoneInfo("UTC")
    except Exception:  # noqa: BLE001 - "(PST)", a typo: read as UTC
        zone = _ZoneInfo("UTC")
    local = _dt.datetime.fromtimestamp(now - LIMIT_RESET_GRACE_S, zone)
    at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if at <= local:
        at = (at.replace(tzinfo=None) + _dt.timedelta(days=1)).replace(tzinfo=zone)   # same wall time, next day
    return at.timestamp()



# ---- list prices ----------------------------------------------------------------------------------------------------
# $ per million tokens: (input, output, cache read, cache write 5 min). First match on the model id wins; an
# unknown model gets the last row (Opus list price: rather too much than a budget that never stops).
PRICES: tuple[tuple[str, tuple[float, float, float, float]], ...] = (
    ("opus-5-5", (4.0, 20.0, 0.2, 5.0)),
    ("sonnet-5-5", (2.0, 10.0, 0.1, 2.5)),
    ("sonnet-5", (2.0, 10.0, 0.2, 2.5)),
    ("haiku-5", (0.1, 0.5, 0.01, 0.125)),
    ("fable-5-2", (8.0, 40.0, 0.2, 10.0)),
    ("mythos-5-2", (8.0, 40.0, 0.2, 10.0)),
    ("fable-5-1", (10.0, 50.0, 0.25, 12.5)),
    ("mythos-5-1", (10.0, 50.0, 0.25, 12.5)),
    ("fable", (10.0, 50.0, 1.0, 12.5)),
    ("mythos", (10.0, 50.0, 1.0, 12.5)),
    ("haiku", (1.0, 5.0, 0.1, 1.25)),
    ("sonnet", (3.0, 15.0, 0.3, 3.75)),
    ("", (5.0, 25.0, 0.5, 6.25)),
)


CHARS_PER_TOKEN = 4.0       # rough size of a token in characters (English text, code, JSON)
HIDDEN_PER_MESSAGE = 300    # reasoning tokens of a message that the stream hides (measured median ~320, p10 107, p90 563)


def price(model: str) -> tuple[float, float, float, float]:
    m = (model or "").lower()
    return next(p for k, p in PRICES if k in m)


def cost_of(usage: dict, model: str) -> float:
    p = price(model)
    return sum(int(usage.get(k) or 0) * p[i] for i, k in enumerate(C.USAGE_KEYS)) / 1e6


# ---- threads and the CLI's own files --------------------------------------------------------------------------------
CLAIM_MAX = 64 * 1024                                 # bytes of a claim file read (a few hundred in practice)


def free_stale_claim(csid: str, env: dict) -> int:
    """Claude Code records each running conversation in <config>/sessions/<pid>.json and refuses `--resume` of a thread
    that file claims ("Session ID ... is already in use"), even when that process is gone: a turn killed with the
    server (reboot, OOM, a stray kill) then made every later message of the session fail. Removes the claims on this
    thread left by a process that no longer runs (same pid reused by another process: also stale)."""
    import sys
    from pathlib import Path
    root = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "sessions"
    n = 0
    for p in root.glob("*.json"):
        if not p.stem.isdigit() or p.is_symlink() or not p.is_file():
            continue                                    # a FIFO or a link there would hang or lead the turn elsewhere
        try:
            with p.open("rb") as f:
                claim = _json.loads(f.read(CLAIM_MAX + 1))
        except (OSError, ValueError):
            continue                                    # unreadable, or over CLAIM_MAX (cut: not JSON)
        if not isinstance(claim, dict) or claim.get("sessionId") != csid:
            continue
        try:
            start = Path(f"/proc/{p.stem}/stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            start = None                                # no such process
        if start is None and sys.platform == "darwin":  # no /proc: only "is it running" is known there
            try:
                _os.kill(int(p.stem), 0)
                continue
            except (OSError, ValueError):
                pass
        if start is not None and str(claim.get("procStart") or start) == start:
            continue                                    # still running: really in use
        p.unlink(missing_ok=True)
        n += 1
    return n


UPDATE_LOCK = ".claude-update.lock"     # maxxing.claude_update holds it (exclusive) while it updates Claude Code
UPDATE_WAIT_S = 420


def in_use(note=None) -> int | None:
    """A shared flock on <state>/.claude-update.lock (fd, closed by the caller), waiting for an update in progress
    (at most UPDATE_WAIT_S, said in the session through `note`): an automatic update never replaces the files of a
    running Claude. None when there is no state dir: the turn runs anyway."""
    import fcntl
    import time
    from maxxing import config
    try:
        fd = _os.open(config.STATE / UPDATE_LOCK, _os.O_RDWR | _os.O_CREAT, 0o600)
    except OSError:
        return None
    end = time.time() + UPDATE_WAIT_S
    told = False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.time() >= end:
                if note:
                    note("The Claude Code update is still running: this turn starts anyway.", "warn")
                return fd                              # a stuck update must not stop the turns
            if not told and note:
                told = True
                note(f"Claude Code is being updated: this turn starts as soon as it is done "
                     f"(at most {UPDATE_WAIT_S // 60} min).")
            time.sleep(0.5)
        except OSError:
            return fd


class ClaudeStream(C.Stream):
    def __init__(self) -> None:
        self.seen: set[str] = set()

    def feed(self, line: str) -> list[dict]:
        try:
            ev = _json.loads(line)
        except (ValueError, RecursionError):
            return []
        return translate(ev, self.seen) if isinstance(ev, dict) else []

    def raw(self, line: str) -> str | None:
        from maxxing.sessions import clip
        if '"stream_event"' in line[:40] or clip.drop_line(line):       # partial text, progress-only lines
            return None
        return clip.clip_line(line)


class Talk(C.Conversation):
    """A kept `claude -p` without tools that streams its reply word by word (the voice says a sentence as soon as it
    is whole)."""

    def __init__(self, engine: "Driver", system: str, model: str = "", cwd: str = ""):
        import queue
        import subprocess
        import threading
        self.engine = engine
        cmd = [claude_bin(), "-p", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages", *(["--model", model] if model else []), "--tools", "",
               "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands",
               "--system-prompt", system]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, bufsize=1, cwd=cwd or None, env=claude_env(None, "default"))
        self.lines: "queue.Queue[str | None]" = queue.Queue()
        self.open_turn = False
        threading.Thread(target=self._read, daemon=True, name="conversation").start()

    def _read(self) -> None:
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def _finish_turn(self) -> None:
        import queue
        import time
        end = time.time() + self.TURN_TIMEOUT_S
        while time.time() < end:
            try:
                line = self.lines.get(timeout=max(0.1, end - time.time()))
            except queue.Empty:
                break
            if line is None or '"type":"result"' in line.replace(" ", ""):
                break
        self.open_turn = False

    def ask(self, text: str):
        import queue
        import time
        if self.open_turn:                                 # the previous reply was cut (the user spoke over it)
            self._finish_turn()
            text = "[They went on before your reply ended: answer what they said as a whole]\n" + text
        msg = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}
        try:
            self.proc.stdin.write(_json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise C.ConversationError("stopped", "The voice stopped") from None
        self.open_turn = True
        end = time.time() + self.TURN_TIMEOUT_S
        streamed = False
        while time.time() < end:
            try:
                line = self.lines.get(timeout=max(0.1, end - time.time()))
            except queue.Empty:
                break
            if line is None:
                raise C.ConversationError("stopped", "The voice stopped")
            try:
                ev = _json.loads(line)
            except ValueError:
                continue
            kind = ev.get("type")
            if kind == "stream_event":
                d = (ev.get("event") or {}).get("delta") or {}
                if d.get("type") == "text_delta" and d.get("text"):
                    streamed = True
                    yield d["text"]
            elif kind == "assistant" and not streamed:     # no partial messages: the whole reply at once
                for part in (ev.get("message") or {}).get("content") or []:
                    if part.get("type") == "text":
                        yield part.get("text") or ""
            elif kind == "result":
                self.open_turn = False
                if ev.get("is_error") and not streamed:
                    raise C.ConversationError("failed", str(ev.get("result") or "The voice failed")[:300])
                return
        raise C.ConversationError("timeout", "The voice did not answer")


class Driver(C.Engine):
    id, label = ID, LABEL
    plain_prompt = True                              # `claude -p` reads a text prompt on stdin when it is not streamed

    def stream(self) -> C.Stream:
        return ClaudeStream()

    def launch(self, spec: C.TurnSpec) -> C.LaunchPlan:
        """`claude -p` for this turn: stream-json out (and in, when the process stays open), the policy as
        `--settings`, the thread as `--session-id` (new) or `--resume`."""
        from maxxing import config, engines, providers
        cfg = config.load_config()
        b = [*engines.command(self.id), "-p", "--output-format", "stream-json", "--verbose"]
        b += permission_args(spec.mode)[0] + settings_args(turn_settings(spec.policy, cfg))
        # one flag only: Claude Code keeps the last of several
        b += ["--append-system-prompt", "\n\n".join(
            x for x in ("" if cfg.get("background_agents") else FOREGROUND_AGENTS, spec.system) if x)]
        if spec.subagents:
            b += ["--agents", _json.dumps(spec.subagents, separators=(",", ":"), ensure_ascii=False)]
        b += ["--model", providers.cli_model(self.id, spec.model)] if spec.model else []
        b += ["--effort", spec.effort] if spec.effort else []
        if spec.tools_free:
            b += ["--allowedTools", ",".join(_native_all(spec.tools_free))]
        if spec.tools_off:
            b += ["--disallowedTools", ",".join(_native_all(spec.tools_off))]
        if spec.budget_usd is not None:                  # Claude Code stops the turn itself once it is spent
            b += ["--max-budget-usd", _usd(spec.budget_usd)]
        for d in spec.add_dirs:
            b += ["--add-dir", d]
        b += ["--strict-mcp-config"] if spec.mcp_strict else []
        for f in spec.mcp_configs:
            b += ["--mcp-config", f]
        b += ["--permission-prompt-tool", spec.approval_tool] if spec.approval_tool else []
        b += ["--input-format", "stream-json"] if spec.stream else []
        b += ["--session-id", spec.thread] if spec.fresh else ["--resume", spec.thread]
        env = self._env(spec.model, spec.env, spec.mode, spec.keys, spec.path, spec.agent)
        env.update({k: str(v) for k, v in spec.env.items() if k.startswith("MAXXING_")})
        window = compact_window_env(spec.compact_window)
        if window:
            env.setdefault("CLAUDE_CODE_AUTO_COMPACT_WINDOW", str(window))
        if spec.subagent_model:                         # (a `model:` line of an agent file still wins)
            env["CLAUDE_CODE_SUBAGENT_MODEL"] = spec.subagent_model
        return C.LaunchPlan(argv=b, env=env, cwd=spec.cwd)

    def _env(self, model: str, extra: dict | None, mode: str = "default", keys=None, path: str | None = "",
             agent: bool = False) -> dict:
        from maxxing import config, providers
        env = claude_env(extra, mode, keys, path=path)
        for k, v in providers.engine_env(config.load_config(), self.id, model, agent=agent).items():
            if v:                                        # the keys selected in Settings -> Providers
                env[k] = v
            else:
                env.pop(k, None)                         # Claude Code on OpenRouter: never its own credentials
        return env

    def _oneshot(self, cmd: list[str], prompt: str, cwd: str, env: dict, timeout: float) -> dict:
        """`claude -p --output-format json` -> {ok, text, cost (the total it reports), duration_ms, error, rc}."""
        import signal
        import subprocess
        out = {"ok": False, "text": "", "cost": 0.0, "duration_ms": 0, "error": ""}
        try:                                             # its own process group: a timeout stops its children too
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, cwd=cwd, env=env, start_new_session=True)
        except (OSError, ValueError) as e:
            out.update(error=f"{self.label} could not start: {e}"[:300], spawn_failed=True)
            return out
        import time
        deadline, data_in = time.monotonic() + timeout, prompt
        try:                                             # waits for claude itself, not for the end of its stdout:
            while True:                                  # a descendant that left the group may keep it open
                try:
                    stdout, stderr = p.communicate(input=data_in,
                                                   timeout=max(0.05, min(0.5, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    data_in = None                       # (a retry must not send the input again)
                    if p.poll() is None:
                        if time.monotonic() >= deadline:
                            raise
                        continue
                try:                                     # claude exited: a short grace, then what it wrote
                    stdout, stderr = p.communicate(timeout=2)
                except subprocess.TimeoutExpired as e:
                    stdout, stderr = (x.decode("utf-8", "replace") if isinstance(x, bytes) else (x or "")
                                      for x in (e.output, e.stderr))
                    for f in (p.stdout, p.stderr):
                        try:
                            f.close()
                        except OSError:
                            pass
                break
        except subprocess.TimeoutExpired:                # MCP servers and shells it started must not outlive it
            try:
                _os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            try:                                         # a descendant that left the group may keep the pipes open
                p.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                for f in (p.stdout, p.stderr):
                    try:
                        f.close()
                    except OSError:
                        pass
                p.wait()
            out.update(error=f"No answer from {self.label} after {int(timeout)} s", timeout=True)
            return out
        if p.pid > 0:                                    # claude ended: what it left in its group goes with it
            try:                                         # (never 0: killpg(0) would be our own group)
                _os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        r = subprocess.CompletedProcess(cmd, p.returncode, stdout, stderr)
        try:
            data = _json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):                   # an unexpected last line: no answer, not a crash
            data = {}
        try:
            cost = float(data.get("total_cost_usd") or 0)
            ms = float(data.get("duration_ms") or 0)
        except (TypeError, ValueError):
            cost, ms = 0.0, 0.0
        out.update(text=str(data.get("result") or ""), cost=cost if _math.isfinite(cost) else 0.0,
                   duration_ms=int(ms) if _math.isfinite(ms) else 0, rc=r.returncode)
        if r.returncode != 0 or data.get("is_error") or not data:
            errs = data.get("errors") if isinstance(data.get("errors"), list) else []
            out["error"] = ("; ".join(map(str, errs)) or (r.stderr or "").strip()[-300:]
                            or f"{self.label} exited with code {r.returncode}")[:300]
            return out
        out["ok"] = True
        return out

    def quick(self, prompt: str, *, system: str = "", model: str = "", tools=(), add_dirs=(), append_system: str = "",
              policy: C.Policy | None = None, timeout: float = 90, cwd: str = "", env_extra: dict | None = None) -> dict:
        from maxxing import config, engines, providers
        cmd = [*engines.command(self.id), "-p", "--output-format", "json", "--no-session-persistence",
               "--strict-mcp-config", "--disable-slash-commands"]
        cmd += ["--model", providers.cli_model(self.id, model)] if model else []
        if tools is not None:
            names = ",".join(t for k in tools for t in KIND_TOOLS.get(k, ()))
            cmd += ["--tools", names] + (["--allowedTools", names] if names else [])
        cmd += ["--system-prompt", system] if system else []
        for d in add_dirs:
            cmd += ["--add-dir", str(d)]
        cmd += settings_args(policy_settings(policy)) if policy is not None else []
        cmd += ["--append-system-prompt", append_system] if append_system else []
        return self._oneshot(cmd, prompt, cwd, self._env(model, env_extra), timeout)

    def fork_ask(self, thread: str, question: str, *, cwd: str, model: str = "", policy: C.Policy | None = None,
                 env_extra: dict | None = None, keys=None, path: str = "", timeout: float = 120,
                 tools_off: list[str] | None = None, budget_usd: float | None = None) -> dict:
        """A question asked on a copy of the thread, read-only, nothing saved (CAPS `aside`). `cost` is the copy's
        running total: it starts from the thread's. An agent's forbidden tools and spending cap carry over (never its
        allowed tools: a question pre-allows nothing)."""
        from maxxing import config, engines, providers
        cmd = [*engines.command(self.id), "-p", "--output-format", "json", *permission_args("plan")[0],
               "--resume", thread, "--fork-session", "--no-session-persistence",
               *settings_args(turn_settings(policy or C.Policy(), config.load_config()))]
        if tools_off:
            cmd += ["--disallowedTools", ",".join(_native_all(tools_off))]
        if budget_usd is not None:
            cmd += ["--max-budget-usd", _usd(budget_usd)]
        cmd += ["--model", providers.cli_model(self.id, model)] if model else []
        return self._oneshot(cmd, question, cwd, self._env(model, env_extra, "plan", keys, path), timeout)

    def release_thread(self, thread: str, env: dict) -> None:
        free_stale_claim(thread, env)

    def loads_upper_memory(self, cwd: str) -> bool:
        return includes_approved(cwd)

    def copy_thread(self, thread: str, src_cwd: str, dst_cwd: str) -> bool:
        """An agent's run continued as a session of the topic: its transcript copied where the topic's sessions look
        (False: nothing to resume)."""
        import shutil
        from maxxing import config
        projects = config.claude_dir() / "projects"
        src = projects / project_slug(src_cwd) / f"{thread}.jsonl"
        dst = projects / project_slug(dst_cwd) / f"{thread}.jsonl"
        if not src.is_file():
            return False
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        return True

    def move_thread(self, thread: str, old_cwd: str, new_cwd: str) -> None:
        """Claude Code keeps a session under ~/.claude/projects/<slug of its cwd>/: follow the new cwd so `--resume`
        keeps working."""
        import logging
        import shutil
        from pathlib import Path
        from maxxing import config
        projects = config.claude_dir() / "projects"
        src = projects / project_slug(old_cwd) / f"{thread}.jsonl"
        if not src.is_file():
            return
        dst = projects / project_slug(new_cwd) / f"{thread}.jsonl"
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        except OSError:
            logging.getLogger("maxxing.sessions.service").warning("could not move transcript %s", src)

    def hold(self, note=None) -> int | None:
        return in_use(note)

    def encode_message(self, text: str) -> str:
        return _json.dumps({"type": "user", "message": {"role": "user",
                                                        "content": [{"type": "text", "text": text}]}}) + "\n"

    def encode_interrupt(self) -> str | None:
        import uuid
        return _json.dumps({"type": "control_request", "request_id": "mx-" + uuid.uuid4().hex[:12],
                            "request": {"subtype": "interrupt"}}) + "\n"

    def encode_answer(self, ask: dict, allow: bool, message: str = "") -> str:
        r = {"behavior": "allow", "updatedInput": ask.get("input") or {}} if allow else \
            {"behavior": "deny", "message": message}
        return _json.dumps({"type": "control_response", "response": {
            "subtype": "success", "request_id": ask.get("id"), "response": r}}) + "\n"

    def enforces(self, walled: bool = True) -> dict[str, str]:
        """Claude Code applies everything itself, in every mode: its sandbox, its permission rules, the agent's hook, its budget."""
        return {"walled": "native", "hidden": "native", "read_only": "native", "network": "native", "deny": "native",
                "allow": "native", "guard": "native", "budget": "native"}

    def start_failure(self, rc: int, stderr: str, errors: list[str]) -> str:
        text = stderr + " " + " ".join(str(e) for e in errors or [])
        if THREAD_EXISTS.search(stderr):
            return "thread_exists"
        return "thread_lost" if THREAD_LOST.search(text) else ""

    def auth_error(self, text: str) -> str | None:
        from maxxing import claude_auth
        return claude_auth.detect(text)

    def record_auth(self, ok: bool, error: str | None, expires_at=None) -> None:
        from maxxing import claude_auth
        if ok:
            claude_auth.record(True, None, "turn", expires_at)
        else:
            claude_auth.record(False, error, "turn")

    def record_limits(self, info) -> None:
        from maxxing import claude_auth
        claude_auth.record_limits(info)

    def mcp_tools(self, server: str) -> str:
        return f"mcp__{server}__* tools"

    def stopped_cost_saved(self, rc: int) -> bool:
        return rc == 143                  # its own exit after a SIGTERM (cost saved first); not after a SIGKILL

    def estimate_cost(self, model: str, usage: dict) -> float:
        return cost_of(usage, model)

    def estimate_output(self, chars: int, reported: int) -> int:
        """The `output_tokens` of a streamed message are a PARTIAL snapshot taken when its first line was written
        (measured on real sessions: 412 tokens where the final `result` says 6 953). A call is therefore also
        estimated from what it wrote at ~CHARS_PER_TOKEN characters per token, plus HIDDEN_PER_MESSAGE tokens of
        reasoning that the stream never shows; the larger is kept (measured on 445 real turns: the whole estimate
        reaches ~80 % of the real output, where the snapshots gave 3 %)."""
        est = (int(chars / CHARS_PER_TOKEN + 0.999) if chars else 0) + HIDDEN_PER_MESSAGE
        return max(reported, est)

    def converse(self, system: str, model: str = "", cwd: str = "") -> C.Conversation:
        return Talk(self, system, model, cwd)

    def account(self) -> dict:
        from maxxing import claude_auth, health
        st = health.claude_auth_state()
        ok = bool(st["ok"])
        return {"ok": ok, "method": st["method"] or "", "detail": st.get("detail") or "",
                "error": "" if ok else ("not signed in" if st["method"] is None else
                                        "its sign-in expired" + (f" ({st['error'][:160]})" if st.get("error") else "")),
                "ends": (claude_auth.ending(st) or "") if ok else "", "checked_at": st.get("checked_at"),
                "fix": "" if ok else "Settings -> Engine -> Claude Code (sign in, or paste a long-lived token)"}

    def doctor(self, live: bool = False, fetch: bool = True) -> list[dict]:
        from maxxing.engines import claude_doctor as d
        got = [d.check_cli(), d.check_version(fetch), d.check_auth(live)]
        return [c for c in got if c]

    def failure_kind(self, text: str, error: str = "") -> str | None:
        return failure_kind(text or "", error or "")

    def limit_reset(self, text: str, now: float) -> float | None:
        return limit_reset(text, now)
