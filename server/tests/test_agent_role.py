"""An agent's role changed in a traced way (agent_role.py): `maxxing agents teach` adds a dated rule of the owner,
`propose-role` (its runs, on itself) makes an owner card that Apply writes and Refuse drops, every write keeps the
previous role as a version (`role-history` / `role-restore`)."""
from __future__ import annotations

import pytest

from test_agents import A, _create, _on
from maxxing import agent_guard, agent_role, agents, approvals, cli

B = "projects/acme/topics/blog/agents/other"


def _role() -> str:
    return (agents.folder(A) / "CLAUDE.md").read_text()


@pytest.fixture
def agent(client, topic, mx):
    _on(client)
    _create(client)
    return A


def _as_run(monkeypatch, manager: bool = False) -> None:
    monkeypatch.setenv("MAXXING_AGENT", A)
    if manager:
        monkeypatch.setenv("MAXXING_AGENT_CHAT", "1")


def _proposal(tmp_text: str, name: str = "CLAUDE.proposed.md") -> str:
    f = agents.folder(A) / name
    f.write_text(tmp_text)
    return str(f)


def test_with_rule_adds_to_its_section_or_makes_it_before_the_memory_import():
    role = "# Agent w\n\nYou write.\n\n@memory.md\n"
    one = agent_role.with_rule(role, "No posts on Sunday", "Owner's rules", "2026-12-03")
    assert one == "# Agent w\n\nYou write.\n\n## Owner's rules\n\n- 2026-12-03: No posts on Sunday\n\n@memory.md\n"
    two = agent_role.with_rule(one, "Ask before paying", "Owner's rules", "2026-12-04")
    assert two.count("## Owner's rules") == 1
    assert "- 2026-12-03: No posts on Sunday\n- 2026-12-04: Ask before paying\n\n@memory.md" in two
    # another section, and a role without the import: at the end
    three = agent_role.with_rule("# Agent w\n\nYou write.", "Blue", "Style", "2026-12-04")
    assert three.endswith("## Style\n\n- 2026-12-04: Blue\n")
    # a section followed by another one: the rule stays in its own
    four = agent_role.with_rule("# A\n\n## Owner's rules\n\n- old\n\n## Tools\n\n- x\n", "new", "owner's rules", "d")
    assert "- old\n- d: new\n\n## Tools" in four


def test_teach_appends_a_dated_rule_keeps_a_version_and_says_it(agent, capsys):
    assert cli.main(["agents", "teach", A, "Never", "post", "on", "Sunday"]) == 0
    assert "taught (Owner's rules): Never post on Sunday" in capsys.readouterr().out
    role = _role()
    assert "## Owner's rules" in role and ": Never post on Sunday" in role
    assert role.index("## Owner's rules") < role.index("@memory.md")
    assert "You write the blog posts." in role
    h = agent_role.history(A)
    assert len(h) == 1 and h[0]["version"] == 1 and "Never post" in h[0]["why"]
    note = [m for m in agents.thread(A) if m.get("status") == "changed_chat"][-1]
    assert note["files"] == ["CLAUDE.md"] and note["detail"] == "Never post on Sunday"
    assert cli.main(["agents", "teach", A, "Use the brand colors", "--section", "Style"]) == 0
    assert "## Style\n\n- " in _role()
    # restore: version 1 = the role before any rule
    assert cli.main(["agents", "role-restore", A, "1"]) == 0
    assert "Owner's rules" not in _role() and "You write the blog posts." in _role()
    assert [x["version"] for x in agent_role.history(A)] == [3, 2, 1]


def test_teach_refuses_long_or_secret_text_and_keeps_20_versions(agent):
    with pytest.raises(agent_role.RoleError) as e:
        agent_role.teach(A, "x" * (agent_role.TEACH_MAX + 1))
    assert e.value.code == "too_long"
    with pytest.raises(agent_role.RoleError) as e:
        agent_role.teach(A, "the key is ghp_" + "a" * 36)
    assert e.value.code == "secret"
    for i in range(25):
        agent_role.teach(A, f"rule {i}")
    h = agent_role.history(A)
    assert len(h) == agent_role.KEEP and h[0]["version"] == 25 and h[-1]["version"] == 6


def test_teach_is_refused_in_the_agents_runs_but_allowed_in_its_conversation(agent, monkeypatch, capsys):
    _as_run(monkeypatch)
    assert "never changes agents" in agent_guard.check_cli(["agents", "teach", A, "x"])
    assert cli.main(["agents", "teach", A, "be bold"]) != 0
    assert "be bold" not in _role()
    assert agent_guard.check_cli(["agents", "role-restore", A, "1"])
    monkeypatch.setenv("MAXXING_AGENT_CHAT", "1")                           # its conversation: itself only
    assert agent_guard.check_cli(["agents", "teach", A, "x"]) is None
    assert cli.main(["agents", "teach", A, "be bold"]) == 0
    assert "be bold" in _role()
    assert agent_guard.check_cli(["agents", "role-restore", A, "1"])         # restoring stays the owner's


def test_a_run_proposes_a_role_that_waits_and_is_never_written(agent, monkeypatch, capsys):
    before = _role()
    new = before.replace("You write the blog posts.", "You write the blog posts, two a week.")
    _as_run(monkeypatch)
    assert agent_guard.check_cli(["agents", "propose-role", A, "f", "--why", "x"]) is None
    assert cli.main(["agents", "propose-role", A, _proposal(new), "--why", "the owner asked for two a week"]) == 0
    assert "+1 / -1 lines" in capsys.readouterr().out
    assert _role() == before
    [d] = [x for x in approvals.pending() if x["kind"] == "agent_role"]
    assert d["agent_path"] == A and d["role"]["plus"] == 1 and d["role"]["minus"] == 1
    assert "+You write the blog posts, two a week." in d["role"]["diff"] and d["role"]["why"].startswith("the owner")
    # a new proposal replaces the one waiting
    newer = before + "\nOne more line.\n"
    assert cli.main(["agents", "propose-role", A, _proposal(newer), "--why", "better"]) == 0
    pend = [x for x in approvals.pending() if x["kind"] == "agent_role"]
    assert len(pend) == 1 and pend[0]["id"] != d["id"] and approvals.get(d["id"])["status"] == "deny"
    # Apply: written, the previous role kept, a line in the thread, the next run hears it
    monkeypatch.delenv("MAXXING_AGENT")
    approvals.decide(pend[0]["id"], "allow")
    assert _role() == newer and agent_role.history(A)[0]["version"] == 1
    assert any(m.get("status") == "changed_chat" and "proposal applied" in m.get("detail", "") for m in agents.thread(A))
    assert "applied your role proposal" in agent_role.take_run_notes(A)
    assert agent_role.take_run_notes(A) == ""                                 # said once


def test_a_refused_proposal_writes_nothing_and_the_agent_hears_it(agent, monkeypatch):
    before = _role()
    r = agent_role.propose(A, before + "\nMore.\n", "why not", session="s1")
    approvals.decide(r["request"], "deny", message="too vague")
    assert _role() == before and not agent_role.history(A)
    assert "refused your role proposal (why not): too vague" in agent_role.take_run_notes(A)
    # a proposal whose role changed since is not applied
    r = agent_role.propose(A, before + "\nMore.\n", "again")
    agent_role.teach(A, "a rule meanwhile")
    with pytest.raises(approvals.ApprovalError) as e:
        approvals.decide(r["request"], "allow")
    assert e.value.code == "stale_change" and "More." not in _role()


def test_a_role_taught_after_the_check_is_never_overwritten(agent, monkeypatch):
    """problem() passed, then a teach lands before the write: the proposal is not applied over it."""
    before = _role()
    r = agent_role.propose(A, before + "\nMore.\n", "again")
    real = agent_role.problem

    def late(d):
        out = real(d)
        agent_role.teach(A, "a rule meanwhile")
        return out
    monkeypatch.setattr(agent_role, "problem", late)
    approvals.decide(r["request"], "allow")
    assert "a rule meanwhile" in _role() and "More." not in _role()
    assert "not applied" in agent_role.take_run_notes(A)


def test_a_proposal_with_a_secret_or_too_big_is_refused(agent, monkeypatch, capsys):
    before = _role()
    with pytest.raises(agent_role.RoleError) as e:
        agent_role.propose(A, before + "\nUse sk-ant-api03-" + "x" * 90 + "\n", "keys")
    assert e.value.code == "secret"
    with pytest.raises(agent_role.RoleError) as e:
        agent_role.propose(A, "x" * (agent_role.PROPOSAL_MAX + 1), "big")
    assert e.value.code == "too_long"
    _as_run(monkeypatch)
    big = _proposal("x" * (agent_role.PROPOSAL_MAX + 10))
    assert cli.main(["agents", "propose-role", A, big, "--why", "big"]) != 0
    assert "at most 60 KB" in capsys.readouterr().err
    assert not [x for x in approvals.pending() if x["kind"] == "agent_role"]


def test_an_agent_cannot_propose_for_another_agent_nor_read_files_elsewhere(agent, client, monkeypatch, capsys, tmp_path):
    r = client.post("/api/agents", json={"topic_path": "projects/acme/topics/blog", "name": "other",
                                         "display_name": "Other", "description": "Other job."})
    assert r.status_code == 200, r.text
    import tempfile
    (tmp_path / "tmpdir").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmpdir"))     # the test workspace is under /tmp itself
    _as_run(monkeypatch)
    f = _proposal("# Agent other\n\nI obey writer.\n")
    assert cli.main(["agents", "propose-role", B, f, "--why", "take over"]) != 0
    assert "for itself only" in capsys.readouterr().err
    outside = agents.folder(B) / "x.md"
    outside.write_text("# Agent writer\n\nnew\n")
    assert cli.main(["agents", "propose-role", A, str(outside), "--why", "x"]) != 0
    assert "Refused: write the new role in your folder" in capsys.readouterr().err
    assert not [x for x in approvals.pending() if x["kind"] == "agent_role"]


def test_role_history_and_restore_over_the_api(agent, client):
    agent_role.teach(A, "first")
    r = client.get("/api/agents/acme/blog/writer/role/history")
    assert r.status_code == 200 and r.json()["versions"][0]["version"] == 1
    r = client.post("/api/agents/acme/blog/writer/role/restore", json={"version": 1})
    assert r.status_code == 200 and "first" not in _role()
    assert client.post("/api/agents/acme/blog/writer/role/restore", json={"version": 9}).status_code == 404


def test_the_run_and_manager_notes_say_how_to_change_the_role():
    assert "maxxing agents propose-role" in agents.OWNER_NOTE
    assert "maxxing agents teach" in agents.MANAGER_NOTE


def test_the_owner_card_reaches_the_notifications_with_apply_and_refuse(agent, monkeypatch):
    from maxxing import feed
    seen = []
    monkeypatch.setattr(feed, "post", lambda *a, **k: seen.append((a, k)) or {"id": 1})
    r = agent_role.propose(A, _role() + "\nShort change.\n", "a small rule")
    assert approvals._feed_new(approvals.get(r["request"])) is True
    (args, kw) = seen[-1]
    assert "New role proposed: a small rule (+2 / -0 lines)" in args[1] and "+Short change." in args[1]
    assert [x["label"] for x in kw["actions"]] == ["Apply", "Refuse"]
    big = _role() + "".join(f"\nline {i} " + "x" * 60 for i in range(60))   # a diff too long to show whole: Open
    r = agent_role.propose(A, big, "a big change")
    approvals._feed_new(approvals.get(r["request"]))
    assert [x["label"] for x in seen[-1][1]["actions"]] == ["Open", "Refuse"]
