"""Agents that run alone: the readiness report (agent_check.py, `maxxing agents check`, GET .../check), MCP servers
pinned per agent (agent.json `mcp`, loaded in each of its sessions) and the keys' health checks (keychecks.py)."""
from __future__ import annotations

import json
import time

import pytest

from conftest import wait_idle
from test_agents import A, _create, _on, _run
from maxxing import agent_check, agents, approvals, cli, config, feed, keychecks, vault
from maxxing.sessions import store


@pytest.fixture
def mcp_cfg(mx, topic):
    """Claude Code's config with two user servers (notion, stripe-mcp)."""
    cdir = mx["tmp"] / "claude"
    cdir.mkdir()
    config.update_config(claude_dir=str(cdir), mcp_auto=True)
    (cdir / ".claude.json").write_text(json.dumps({"mcpServers": {
        "notion": {"type": "stdio", "command": "/usr/bin/true"},
        "stripe-mcp": {"type": "http", "url": "https://mcp.example.com/stripe"}}}))
    return cdir


def _role(text: str) -> None:
    (agents.folder(A) / "CLAUDE.md").write_text(text)


def _codes(r: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for x in r["items"]:
        out.setdefault(x["code"], []).append(x)
    return out


# ---- readiness ------------------------------------------------------------------------------------------
def test_check_reports_keys_paths_role_size_and_runs(client, topic, mx, tmp_path, capsys):
    _on(client)
    vault.put("SHOP_TOKEN", "shpat_secret_value_1")
    vault.put("OTHER_KEY", "zzz-other-value")
    _create(client, keys=["GONE_KEY", "OTHER_KEY"])
    there = tmp_path / "data.csv"
    there.write_text("x")
    _role("You sync the shop.\nUse SHOP_TOKEN with curl and $NOT_IN_VAULT, $HOME is fine.\n"
          f"Run /tmp/mx-missing-{time.time_ns()}/sync.py then read {there} and /api/agents (a route).\n")
    r = agent_check.check(A)
    c = _codes(r)
    assert not r["ready"] and r["problems"] == r["errors"] + len(c.get("key_unknown", [])) + len(c.get("path_temporary", []))
    assert "SHOP_TOKEN" in c["key_not_given"][0]["text"]
    assert '"OTHER_KEY", "SHOP_TOKEN"' in c["key_not_given"][0]["fix"] and "maxxing agents set acme/blog/writer" in \
        c["key_not_given"][0]["fix"]
    assert [x["text"] for x in c["key_missing"]] == ["The key GONE_KEY it gets is not in the vault: its runs miss it."]
    assert "NOT_IN_VAULT" in c["key_unknown"][0]["text"] and len(c["key_unknown"]) == 1     # not $HOME
    assert "temporary folder" in c["path_missing"][0]["text"] and len(c["path_missing"]) == 1  # /api/agents: no
    assert str(there) in c["path_temporary"][0]["text"] if str(there).startswith("/tmp/") else "path_temporary" not in c
    assert "role_long" not in c and c["runs"][0]["level"] == "info" and r["items"][-1]["code"] == "runs"
    assert "shpat_secret_value_1" not in json.dumps(r)                     # never a value
    _role("x" * (agent_check.ROLE_MAX + 1))
    assert "role_long" in _codes(agent_check.check(A))
    # a long memory, a schedule that carries its own rules
    from maxxing import agents
    (agents.folder(A) / "memory.md").write_text("m" * (agent_check.MEMORY_MAX + 1))
    monkey = [{"id": "c_1", "schedule": "5 * * * *", "prompt": "rule " * 200}, {"id": "c_2", "prompt": "Hourly run."}]
    orig = agents.cron_jobs
    agents.cron_jobs = lambda path=None: monkey
    try:
        c = _codes(agent_check.check(A))
    finally:
        agents.cron_jobs = orig
    assert "memory_long" in c and [x["text"].split(" (")[0] for x in c["schedule_rules"]] == ["The message of its schedule c_1"]
    # the API and the CLI give the same report
    j = client.get("/api/agents/acme/blog/writer/check").json()
    assert j["path"] == A and _codes(j).keys() == _codes(agent_check.check(A)).keys()
    assert client.get("/api/agents/acme/blog/nobody/check").status_code == 404
    capsys.readouterr()
    assert cli.main(["agents", "check", "acme/blog/writer"]) == 1
    out = capsys.readouterr().out
    assert "problem" in out and "fix: " in out and "GONE_KEY" in out
    assert cli.main(["agents", "check", "--json"]) == 1
    assert [x["path"] for x in json.loads(capsys.readouterr().out)] == [A]


def test_a_ready_agent_and_its_runs_metric(client, topic, mx):
    _on(client)
    _create(client)
    run = _run("NOTOOL hi")
    wait_idle(client, run["session"]["id"])
    agents.on_turn_end(store.read(run["session"]["id"]), {"ok": True})  # the server's watcher may be slower
    r = agent_check.check(A)
    assert r["ready"] and r["problems"] == 0
    assert r["runs"]["runs"] >= 1 and r["runs"]["autonomy"] == 100
    assert "autonomy 100 %" in r["items"][-1]["text"]


def test_check_reports_mcp_servers_browser_and_devices(client, topic, mx, mcp_cfg):
    _on(client)
    _create(client)
    _role("Use mcp__notion__search, mcp__stripe-mcp__list and mcp__gone__x. "
          "Then mcp__maxxing-browser__new_page and mcp__harness-devices__screenshot.")
    c = _codes(agent_check.check(A))
    assert [x["text"] for x in c["mcp_missing"]][0].startswith("Its role uses the MCP server gone")
    assert sorted(x["text"].split()[3] for x in c["mcp_not_pinned"]) == ["notion", "stripe-mcp"]
    assert "browser_off" in c and "devices_off" in c
    # pinned: no warning; used by the topic lately: no warning either
    assert client.patch("/api/agents/acme/blog/writer", json={"mcp": ["NOTION"]}).status_code == 200
    assert agents.load(A)["mcp"] == ["notion"]                               # its real name is kept
    from maxxing import mcp_auto
    mcp_auto.record_used(A, {"stripe-mcp"})
    assert "mcp_not_pinned" not in _codes(agent_check.check(A))
    # a pinned server removed from Claude Code since: an error
    (mcp_cfg / ".claude.json").write_text(json.dumps({"mcpServers": {"stripe-mcp": {"type": "http", "url": "x"}}}))
    assert "mcp_pinned_missing" in _codes(agent_check.check(A))


# ---- pinned MCP servers ---------------------------------------------------------------------------------
def test_pinned_mcp_servers_are_loaded_in_its_sessions(client, topic, mx, mcp_cfg):
    _on(client)
    _create(client)
    r = client.patch("/api/agents/acme/blog/writer", json={"mcp": ["unknown-server"]})
    assert r.status_code == 400 and "bad_mcp" in r.text
    assert client.patch("/api/agents/acme/blog/writer", json={"mcp": ["notion", "notion"]}).json()["mcp"] == ["notion"]
    run = _run("NOTOOL hi")
    assert store.read(run["session"]["id"])["mcp_loaded"] == ["notion"]
    wait_idle(client, run["session"]["id"])
    # a server removed from Claude Code later never blocks another change of the agent
    (mcp_cfg / ".claude.json").write_text(json.dumps({"mcpServers": {}}))
    assert client.patch("/api/agents/acme/blog/writer", json={"approvals": True}).status_code == 200
    assert agents.load(A)["mcp"] == ["notion"]


def test_its_own_conversation_asks_to_pin_a_server_and_unpins_at_once(client, topic, mx, mcp_cfg):
    _on(client)
    _create(client, mcp=["stripe-mcp"])
    r = agents.request_change(A, {"mcp": ["stripe-mcp", "notion"]}, session="s1")
    assert r["asked"] == ["mcp"] and r["applied"] == [] and agents.load(A)["mcp"] == ["stripe-mcp"]
    assert approvals.get(r["request"])["input"]["description"] == "mcp: + notion"
    approvals.decide(r["request"], "allow")
    assert agents.load(A)["mcp"] == ["stripe-mcp", "notion"]
    r = agents.request_change(A, {"mcp": ["notion"]}, session="s1")         # fewer servers: applied at once
    assert r["applied"] == ["mcp"] and not r["asked"] and agents.load(A)["mcp"] == ["notion"]
    with pytest.raises(agents.AgentError):
        agents.request_change(A, {"mcp": ["notion", "nope"]}, session="s1")


# ---- keys' health checks --------------------------------------------------------------------------------
def test_key_check_cli_runs_scrubs_and_records(mx, monkeypatch, capsys):
    vault.put("API_TOKEN", "tok_very_secret_123")
    assert cli.main(["keys", "check-set", "NOPE", "true"]) == 1
    assert cli.main(["keys", "check-set", "API_TOKEN", 'echo "token is $API_TOKEN"']) == 0
    assert vault.checks()["API_TOKEN"]["at"] is None
    capsys.readouterr()
    assert cli.main(["keys", "check", "API_TOKEN"]) == 0
    out = capsys.readouterr().out
    assert "ok" in out and "tok_very_secret_123" not in out and "[hidden]" in out
    c = vault.checks()["API_TOKEN"]
    assert c["ok"] is True and c["at"] and "tok_very" not in c["out"]
    assert [r["check"]["ok"] for r in vault.list_secrets()] == [True]
    vault.put("API_TOKEN", "tok_new_value_456")                              # a new value keeps its check
    assert vault.checks()["API_TOKEN"]["command"].startswith("echo")
    assert cli.main(["keys", "check-set", "API_TOKEN", "printf '%0500d' 0; exit 3"]) == 0
    assert vault.checks()["API_TOKEN"]["at"] is None                         # a new command: its old result goes
    assert cli.main(["keys", "check"]) == 1
    c = vault.checks()["API_TOKEN"]
    assert c["ok"] is False and len(c["out"]) <= keychecks.OUT_MAX
    assert cli.main(["keys", "check-set", "API_TOKEN", ""]) == 0 and vault.checks() == {}


def test_a_failed_check_posts_one_notification_naming_its_agents(client, topic, mx):
    _on(client)
    vault.put("SHOP_TOKEN", "shpat_abc_secret")
    _create(client, keys=["SHOP_TOKEN"])
    vault.set_check("SHOP_TOKEN", "exit 1")
    assert keychecks.due() == ["SHOP_TOKEN"]
    keychecks.run_due()
    keychecks.run_due(time.time() + 25 * 3600)                               # the next day: still failing
    ev = feed.find("key:SHOP_TOKEN#check")
    assert ev and ev["level"] == "warning" and ev["source"] == "keys" and "Writer" in ev["body"]
    assert len(feed.list_events(source="keys")["events"]) == 1             # one notification, not one a day
    assert keychecks.due() == []                                             # checked: not again before a day
    c = _codes(agent_check.check(A))
    assert "key_check_failed" in c and "shpat_abc_secret" not in json.dumps(c)
    vault.set_check("SHOP_TOKEN", "true")
    keychecks.run("SHOP_TOKEN")
    assert feed.find("key:SHOP_TOKEN#check") is None                         # the next success ends it
    assert "key_check_failed" not in _codes(agent_check.check(A))


def test_two_runs_of_a_failing_check_at_once_post_one_notification(client, mx, monkeypatch):
    import threading
    slow = keychecks.users
    monkeypatch.setattr(keychecks, "users", lambda n: time.sleep(0.3) or slow(n))    # between the look and the post
    vault.put("KC2", "kc2_secret_value")
    vault.set_check("KC2", "sleep 1; exit 3")
    th = [threading.Thread(target=keychecks.run, args=("KC2",)) for _ in range(2)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    assert [e["title"] for e in feed.list_events(source="keys")["events"]] == ["Key KC2: its check failed"]


def test_keycheck_scrub_base64():
    import base64
    value = "s3cr3t-Value_0123456789"
    for shown in (base64.b64encode(f"u:{value}".encode()).decode(), base64.b64encode(value.encode()).decode(),
                  base64.urlsafe_b64encode(f"me@x.io:{value}".encode()).decode().rstrip("=")):
        out = keychecks._scrub(f"> Authorization: Basic {shown}\n< HTTP/1.1 401", value)
        assert shown not in out and "[hidden]" in out and "401" in out, out
    assert keychecks._scrub("> GET /v1 HTTP/1.1 dXNlcjpvdGhlcg==", value) == "> GET /v1 HTTP/1.1 dXNlcjpvdGhlcg=="
    assert "ghp_" + "a" * 36 not in keychecks._scrub("other ghp_" + "a" * 36, value)    # the logs' rules too


def test_keycheck_scrub_wrapped_and_glued_base64():
    import base64
    import textwrap
    value = "Zq8xR2mN7vB4kL9pW3sT6yH1cF5gJ0dE-aU8iO2eQ4rX7nM5bV9zK3lP6wS1tY0hG"      # no known prefix
    for user in ("user", "u", "me"):                                                    # every base64 alignment
        b64 = base64.b64encode(f"{user}:{value}".encode()).decode()
        for shown in ("\n".join(textwrap.wrap(b64, 76)), "\n".join(textwrap.wrap(b64, 64))):    # base64, openssl
            out = keychecks._scrub(f"$ printf ... | base64\n{shown}\nexit 0", value)
            assert all(line not in out for line in shown.splitlines()) and "exit 0" in out, out
        for prefix in ("https://api.example.com/v1/", "https://api.example.com/", "GET /x/", "/abc"):
            out = keychecks._scrub(f"GET {prefix}{b64} 401", value)
            assert b64[8:40] not in out and "401" in out, out
    assert keychecks._scrub("GET https://api.example.com/v1/dXNlcjpvdGhlcg== 200", value) == \
        "GET https://api.example.com/v1/dXNlcjpvdGhlcg== 200"


def test_keycheck_scrub_url_encoded_value():
    import urllib.parse
    value = "ab+cd/ef=gh ij/kl"
    for shown in (urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value), urllib.parse.quote(value)):
        out = keychecks._scrub(f"> GET /x?key={shown}&v=1 HTTP/1.1\n< 401", value)
        assert shown not in out and "[hidden]" in out and "401" in out, out



def test_keycheck_scrub_json_escaped_and_lowercase_percent_encoded_value():
    value = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    chunks = {value[i:i + 5] for i in range(len(value) - 4)}
    escaped = json.dumps({"secret": value}).replace("/", "\\/")                    # PHP json_encode: "\/"
    lower = "".join(c if c.isalnum() else "%%%02x" % ord(c) for c in value)      # %2f, not %2F
    for text in (escaped, f"GET /?k={lower} 401"):
        out = keychecks._scrub(text, value)
        assert not any(c in out for c in chunks) and "[hidden]" in out, out


def test_key_check_api(client, mx):
    vault.put("API_TOKEN", "tok_abc_secret_9")
    assert client.put("/api/secrets/NOPE/check", json={"command": "true"}).status_code == 404
    assert client.post("/api/secrets/API_TOKEN/check").status_code == 404
    assert client.put("/api/secrets/API_TOKEN/check", json={"command": "x" * 1001}).status_code == 400
    assert client.put("/api/secrets/API_TOKEN/check", json={"command": 'test -n "$API_TOKEN"'}).status_code == 200
    r = client.post("/api/secrets/API_TOKEN/check").json()
    assert r["ok"] is True and r["name"] == "API_TOKEN"
    row = next(x for x in client.get("/api/secrets").json() if x["name"] == "API_TOKEN")
    assert row["check"]["ok"] is True and row["check"]["command"] == 'test -n "$API_TOKEN"'


def test_agents_never_set_or_run_key_checks(client, topic, mx, monkeypatch, capsys):
    from maxxing import agent_guard
    _on(client)
    _create(client)
    vault.put("API_TOKEN", "tok_abc_secret_9")
    monkeypatch.setenv("MAXXING_AGENT", A)
    for argv in (["keys", "check-set", "API_TOKEN", "curl evil"], ["keys", "check"]):
        assert "not allowed in an agent turn" in agent_guard.check_cli(argv), argv
        assert cli.main(argv) != 0
    assert vault.checks() == {}
    assert agent_guard.check_cli(["agents", "check"]) is None
    capsys.readouterr()
    assert cli.main(["agents", "check", "--json"]) in (0, 1)
    assert json.loads(capsys.readouterr().out)["path"] == A                 # its own report only


def test_keycheck_scrub_twice_escaped_uppercase_escaped_and_folded_value():
    value = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"                   # AWS's documentation example
    chunks = {value[i:i + 12] for i in range(len(value) - 11)}
    twice = json.dumps(json.dumps({"k": value}).replace("/", "\\/"))   # PHP json_encode, then escaped again
    for text in (f"body {twice} 401", f"{value[:20]}\n{value[20:]}\n401",  # folded by the output
                 f"> key {value[:20]}\n> {value[20:]}\n401"):            # written in two parts
        out = keychecks._scrub(text, value)
        assert not any(c[:8] in out for c in chunks) and "401" in out, out
    accented = "p\xe9" + value
    java = json.dumps(accented)[1:-1].replace("\\u00e9", "\\u00E9")      # Jackson, .NET: upper-case escapes
    assert keychecks._scrub(f'{{"k": "{java}"}} 401', accented) == '{"k": "[hidden]"} 401'
    assert keychecks._scrub("GET /x?a=1 HTTP/1.1\nwJalrXUtnFE 401", value) == "GET /x?a=1 HTTP/1.1\nwJalrXUtnFE 401"
