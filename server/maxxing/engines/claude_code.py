"""Claude Code: the default engine and the reference of the engine protocol (docs/dev/ENGINES.md).

Not an adapter: the runner starts `claude -p` itself (the protocol IS Claude Code's headless one, an adapter would
only copy its stdin to its stdout). This module gives Claude Code the same shape as every other engine module, so
the registry, the API (`/api/engines`) and Settings -> Engine treat it like the others:

    info(cfg, keys) -> {installed, pinned, needs}              its state for the API (its settings: engines.settings_of)
    SETTINGS                                                   the config keys that are its own (kept top-level
                                                               for compatibility: older configs, backups, crons)

Signing in, the model list and the CLI's own updates stay where they were (`claude_auth`, `api/claude.py`,
`claude_update`): Settings -> Engine shows them in Claude Code's panel.
"""
from __future__ import annotations

# Config keys of Claude Code (Settings -> Engine, Claude Code's panel). The settings shared by every engine
# (permission_mode, protect_secrets, auto_compact_tokens, idle_compact_tokens, smart_resume_tokens) are not here.
SETTINGS = ("default_model", "short_titles", "short_titles_model", "claude_auto_update")
PIN = None                                   # its own updates: claude_update (Settings -> Engine, automatic update)


def info(cfg: dict, keys: set[str]) -> dict:
    from maxxing import claude_auth
    from maxxing import engines, providers
    method = claude_auth.auth_method()[0]    # no network call
    signed = bool(method)
    via = engines.provider_of(engines.settings_of(cfg, "claude-code")["model"])
    if not method and via and providers.connected(cfg, via):
        method = via                         # no Claude account: its default model goes through another provider
    return {"installed": True, "pinned": PIN, "signed_in": signed, "needs": [] if method else ["signin"]}
