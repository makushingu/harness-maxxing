"""Loads the CLI sub-commands contributed by each domain (each module calls cli.register)."""
import importlib
import logging

for _m in ("cmd_core", "cmd_cron", "cmd_backup", "cmd_telegram", "cmd_messaging", "cmd_sessions", "cmd_observe", "cmd_voice", "cmd_custom", "cmd_import", "cmd_video", "cmd_memory", "cmd_search", "cmd_memory_review", "cmd_feed", "cmd_packs", "cmd_keys", "cmd_infra", "cmd_twofactor", "cmd_mcp", "cmd_deps", "cmd_agents", "cmd_proxy", "cmd_mail", "cmd_mailserver", "cmd_team", "cmd_browser", "cmd_devices", "cmd_engines", "cmd_local_models", "cmd_hub", "cmd_heavy", "cmd_jarvis", "cmd_topics", "cmd_webhooks", "cmd_themes", "cmd_community", "cmd_context"):
    try:
        importlib.import_module(f"maxxing.{_m}")
    except ModuleNotFoundError as e:
        if e.name != f"maxxing.{_m}":
            logging.getLogger("maxxing").exception("CLI module %s failed", _m)
