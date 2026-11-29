"""spawn.deny_rules: what "Protect the secrets" keeps out of Claude's tools."""
from __future__ import annotations

from maxxing import config
from maxxing.sessions import spawn


def _denied(path: str) -> bool:
    rules = spawn.deny_rules({"protect_secrets": True})
    return f"Read(/{path})" in rules and f"Edit(/{path})" in rules


def test_deny_covers_claude_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert _denied(str(config.claude_dir() / ".credentials.json"))
    assert not any(".credentials.json" in r for r in spawn.deny_rules({"protect_secrets": False}))


def test_deny_covers_browser_profiles():
    from maxxing import browser
    assert _denied(str(browser.profiles_dir()) + "/**")


def test_deny_state_through_symlink(monkeypatch, tmp_path):
    real = tmp_path / "real-state"
    (real / "ssh").mkdir(parents=True)
    link = tmp_path / "state-link"
    link.symlink_to(real)
    monkeypatch.setattr(config, "STATE", link)
    assert _denied(str(link / "ssh") + "/**") and _denied(str(real / "ssh") + "/**")
    assert _denied(str(real / "secrets.json"))
    rules = spawn.deny_rules({"protect_secrets": True})
    assert len(rules) == len(set(rules))                                         # no rule twice
