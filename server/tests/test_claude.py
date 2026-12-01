from __future__ import annotations

import json

from maxxing import config


def test_status_with_fake_claude(client, mx, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))            # no ~/.claude/.credentials.json
    r = client.get("/api/claude/status").json()
    assert r["installed"] is True and r["version"] == "2.1.0"
    assert r["auth"] == {"ok": False, "method": None, "detail": "Not connected", "checked_at": None,
                         "error": None, "ends_at": None}
    assert r["permission_mode"] == "bypass" and r["default_model"] == ""
    ids = [m["id"] for m in r["models"]]
    assert "claude-opus-5-5" in ids and "claude-haiku-5-5" in ids
    assert {"id": "claude-opus-5-5", "label": "Opus 5.5"}.items() <= next(m for m in r["models"] if m["id"] == "claude-opus-5-5").items()


def test_credentials_file_detected(client, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth": {"subscriptionType": "max"}}')
    monkeypatch.setenv("HOME", str(home))
    auth = client.get("/api/claude/status").json()["auth"]
    assert auth["ok"] and auth["method"] == "credentials" and "(Max plan)" in auth["detail"]


def test_auth_store_test_delete(client, mx, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    r = client.post("/api/claude/auth", json={"kind": "oauth_token", "value": "sk-test-oauth-0123456789"})
    assert r.json() == {"ok": True}
    assert config.get_secret("claude_oauth_token") == "sk-test-oauth-0123456789"
    st = client.get("/api/claude/status").json()["auth"]
    assert st["ok"] and st["method"] == "oauth_token"
    r = client.post("/api/claude/auth", json={"kind": "api_key", "value": "sk-ant-api-0123456789"}).json()
    assert r["ok"] and config.get_secret("claude_oauth_token") == ""      # one credential at a time
    t = client.post("/api/claude/test").json()
    assert t["ok"] and t["model"] == "haiku" and t["ms"] >= 0
    assert client.post("/api/claude/auth", json={"kind": "api_key", "value": "short"}).status_code == 400
    assert client.post("/api/claude/auth", json={"kind": "nope", "value": "x" * 20}).status_code == 422
    assert client.delete("/api/claude/auth").json() == {"ok": True}
    assert client.get("/api/claude/status").json()["auth"]["method"] is None


def test_auth_with_control_or_non_ascii_characters_is_refused(client, mx, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for bad in ("sk-ant-api-0123\x00456789", "sk-ant-api-0123\ud800456789", "sk-ant-api-0123é456789"):
        r = client.post("/api/claude/auth", content=json.dumps({"kind": "api_key", "value": bad}),
                        headers={"content-type": "application/json"})
        assert r.status_code == 400
    assert config.get_secret("anthropic_api_key") in (None, "")


def test_failing_test_reported(client, mx, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    import maxxing.api.claude as cl
    monkeypatch.setattr(cl, "TEST_PROMPT", "FAIL now")
    r = client.post("/api/claude/auth", json={"kind": "api_key", "value": "sk-ant-api-0123456789"}).json()
    assert r["ok"] is False and r["error"]
    auth = client.get("/api/claude/status").json()["auth"]
    assert auth["ok"] is False and auth["detail"].startswith("Last test failed")


def test_settings(client):
    assert client.put("/api/claude/settings", json={"default_model": "claude-opus-5-5",
                                                    "permission_mode": "acceptEdits"}).json() == {"ok": True}
    st = client.get("/api/claude/status").json()
    assert st["default_model"] == "claude-opus-5-5" and st["permission_mode"] == "acceptEdits"
    assert client.put("/api/claude/settings", json={"permission_mode": "yolo"}).status_code == 400


def test_a_broken_default_model_is_refused(client):
    """A NUL or a newline in the model broke every new session; a surrogate was a 500."""
    client.put("/api/claude/settings", json={"default_model": "claude-opus-5-5"})
    for bad in ("claude\x00opus", "claude-opus\nx", "claude-\ud800", "a" * 101):
        r = client.put("/api/claude/settings", content=json.dumps({"default_model": bad}),
                       headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and r.json()["error"] == "invalid"
    assert client.get("/api/claude/status").json()["default_model"] == "claude-opus-5-5"
    for good in ("", "opus", "claude-sonnet-5-5[1m]", "us.anthropic.claude-opus-5-5:0"):
        assert client.put("/api/claude/settings", json={"default_model": good}).status_code == 200


def test_status_survives_a_hand_edited_number(client):
    """The Settings -> Engine -> Claude Code page must load to fix a "300k" typed into config.json (it was a 500)."""
    config.update_config(auto_compact_tokens="300k", smart_resume_tokens=[100000])
    st = client.get("/api/claude/status").json()
    assert st["auto_compact_tokens"] == config.DEFAULT_CONFIG["auto_compact_tokens"]
    assert st["smart_resume_tokens"] == config.DEFAULT_CONFIG["smart_resume_tokens"]


def test_onboarding(client, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    r = client.get("/api/onboarding").json()
    assert r == {"completed": False, "steps": {"password": True, "claude": False, "workspace": False,
                                               "telegram": False, "backup": False, "profile": False}}
    client.post("/api/workspace/projects", json={"name": "acme"})
    client.post("/api/workspace/projects/acme/topics", json={"name": "blog"})
    config.update_config(telegram={"chat_id": 123}, backup={"repo": "acme/memory"}, register={"asked": True})
    config.set_secret("anthropic_api_key", "sk-ant-api-0123456789")
    steps = client.get("/api/onboarding").json()["steps"]
    assert all(steps.values())
    assert client.post("/api/onboarding/complete").json() == {"ok": True, "jobs_enabled": []}
    assert client.get("/api/onboarding").json()["completed"] is True


def test_onboarding_reads_no_topic_description_and_the_config_once(client, monkeypatch, tmp_path):
    from maxxing import workspace
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    client.post("/api/workspace/projects", json={"name": "acme"})
    for name in ("blog", "shop", "docs"):
        client.post("/api/workspace/projects/acme/topics", json={"name": name})
    assert workspace.has_topic() is bool(workspace.list_topics()) is True
    reads, loads, real = [], [], config.load_config
    monkeypatch.setattr(workspace, "read_description", lambda d: reads.append(d) or "")
    monkeypatch.setattr(config, "load_config", lambda *a, **k: loads.append(1) or real(*a, **k))
    assert client.get("/api/onboarding").json()["steps"]["workspace"] is True
    assert reads == [] and len(loads) <= 2, (reads, len(loads))


def test_a_token_that_fails_its_test_keeps_the_one_stored_before(client, mx, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    import maxxing.api.claude as cl
    assert client.post("/api/claude/auth", json={"kind": "oauth_token", "value": "sk-ant-oat-GOODGOODGOOD"}).json()["ok"]
    monkeypatch.setattr(cl, "TEST_PROMPT", "FAIL now")
    r = client.post("/api/claude/auth", json={"kind": "api_key", "value": "sk-ant-api-WRONGWRONG"}).json()
    assert r["ok"] is False and r["error"]
    assert config.get_secret("claude_oauth_token") == "sk-ant-oat-GOODGOODGOOD"
    assert config.get_secret("anthropic_api_key") in (None, "")


def test_a_cli_answer_that_is_not_an_object_is_a_failed_test(client, mx, monkeypatch, tmp_path):
    import maxxing.api.claude as cl
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fake = tmp_path / "claude-null"
    for last in ("null", "42", "[1]"):
        fake.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{last}'\n")
        fake.chmod(0o755)
        monkeypatch.setattr(cl, "_resolved_bin", lambda: str(fake))
        r = client.post("/api/claude/test")
        assert r.status_code == 200 and r.json()["ok"] is False, (last, r.text)


def test_a_test_that_breaks_keeps_the_credential_stored_before(client, mx, monkeypatch, tmp_path):
    import pytest
    import maxxing.api.claude as cl
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert client.post("/api/claude/auth", json={"kind": "oauth_token", "value": "sk-ant-oat-GOODGOODGOOD"}).json()["ok"]

    def boom(*a, **k):
        raise RuntimeError("the test call broke")
    monkeypatch.setattr(cl, "run_test", boom)
    with pytest.raises(RuntimeError):
        client.post("/api/claude/auth", json={"kind": "api_key", "value": "sk-ant-api-NEWNEWNEW"})
    assert config.get_secret("claude_oauth_token") == "sk-ant-oat-GOODGOODGOOD"
    assert config.get_secret("anthropic_api_key") in (None, "")
