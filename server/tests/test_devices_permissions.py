"""The owner's computer or phone is never pre-allowed where approvals or a stricter permission mode apply: a turn
started by outside text (even with the agent's own approvals on), and a session or the owner's conversation in a
topic whose mode is not bypass. Same for the Harness Browser with outside text."""
from __future__ import annotations

from maxxing.sessions import runner

A = "projects/acme/topics/blog/agents/writer"
T = "projects/acme/topics/blog"


def _fake_tools(monkeypatch):
    from maxxing import browser, devices
    from maxxing.browser import turns as bt
    from maxxing.devices import turns as dt
    monkeypatch.setattr(devices, "visible", lambda path: True)
    monkeypatch.setattr(dt, "mcp_config", lambda sid, path, token=None: "/x/dev.json")
    monkeypatch.setattr(browser, "active_for", lambda path: ("session:x", {"id": "main"}, {}))
    monkeypatch.setattr(bt, "mcp_config", lambda *a, **k: "/x/web.json")


def _free(fn, *a, **kw) -> list[str]:
    """The tools the turn never asks for, as Claude Code gets them."""
    from maxxing.engines import claude_code
    free: list[str] = []
    assert fn(*a[:3], free, *a[3:], **kw)
    return [n for r in free for n in claude_code.native_rules(r)]


def test_outside_text_never_gets_the_devices_or_the_browser_pre_allowed(client, topic, mx, monkeypatch):
    from maxxing import agents
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    assert client.post("/api/agents", json={"topic_path": T, "name": "writer", "approvals": True}).status_code == 200
    rs = agents.run_settings(A, outside=True, session="s1")
    assert rs["approvals"] is True and rs["approvals_forced"] is False and rs["outside_forced"] is True
    _fake_tools(monkeypatch)
    assert _free(runner.browser_config, "s1", A, rs) == [] and _free(runner.devices_config, "s1", A, rs) == []
    assert not [r for r in rs.get("tools_free") or [] if "mcp" in r]
    own = agents.run_settings(A, session="s2")                       # its own schedule: the owner gave it the tools
    assert own["outside_forced"] is False
    assert "mcp__harness-devices" in _free(runner.devices_config, "s2", A, own)


def test_a_strict_topic_mode_asks_before_the_devices(monkeypatch):
    _fake_tools(monkeypatch)
    assert "mcp__harness-devices" in _free(runner.devices_config, "s1", T, {})           # bypass: as before
    strict = _free(runner.devices_config, "s1", T, {}, ask=True)                         # ask / default / sandbox...
    assert "mcp__harness-devices__screenshot" in strict and "mcp__harness-devices__wait" in strict   # looking: yes
    assert not [t for t in strict if t.endswith(("__click", "__type", "__key", "__open_app", "__set_text"))]
    assert "mcp__harness-devices" not in strict                                          # acting asks / is refused
