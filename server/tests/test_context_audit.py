"""`maxxing context audit`: what a topic's session loads at its start, biggest first, and what is unused (read only)."""
from __future__ import annotations

import json
import time

from maxxing import cli, config, context_audit, mcp_auto


def _skill(root, name, desc, extra=""):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n{extra}---\n# Body\n" + "x" * 100, encoding="utf-8")
    return d / "SKILL.md"


def _audit(mx, topic, **kw):
    return context_audit.audit(topic, **kw)


def test_chain_follows_parents_and_imports_but_not_code(mx, topic):
    ws = mx["ws"]
    (ws / "CLAUDE.md").write_text("# W\n@memory.md\n")
    (ws / "memory.md").write_text("m" * 400)
    (ws / "projects/acme/CLAUDE.md").write_text("p" * 40)
    t = ws / topic
    (t / "CLAUDE.md").write_text("# T\n`@fake.md` and mail me at a@b.example.com\n```\n@nothere.md\n```\n@memory.md\n" + "t" * 80)
    (t / "memory.md").write_text("n" * 200)
    (t / "fake.md").write_text("must not be read")
    (t / "nothere.md").write_text("must not be read")
    files = {f["path"]: f for f in _audit(mx, topic)["instructions"]}
    mine = {p.replace(str(ws.resolve()), "") for p in files if str(ws.resolve()) in p}
    assert mine == {"/CLAUDE.md", "/memory.md", "/projects/acme/CLAUDE.md", f"/{topic}/CLAUDE.md", f"/{topic}/memory.md"}
    assert files[str(ws.resolve() / "memory.md")]["tokens"] == 100            # characters / 4
    assert files[str(ws.resolve() / "memory.md")]["via"] == "@ in CLAUDE.md"


def test_skills_listing_counts_what_claude_lists_and_flags_unused(mx, topic, monkeypatch):
    cdir = mx["tmp"] / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cdir))
    config.update_config(claude_dir=str(cdir))
    _skill(cdir / "skills", "mine-used", "Does a")
    _skill(cdir / "skills", "mine-idle", "Does b " * 20)
    _skill(cdir / "skills", "mine-slash", "Only by name", "disable-model-invocation: true\n")
    _skill(mx["ws"] / "projects/other/.claude/skills", "elsewhere", "Another project")
    monkeypatch.setattr(context_audit, "used_skills", lambda days: {"mine-used"})
    r = _audit(mx, topic)
    sk = {k["name"]: k for k in r["skills"]}
    assert set(sk) == {"mine-used", "mine-idle"}                      # /name-only and other projects: not listed
    assert sk["mine-idle"]["tokens"] == (len("mine-idle") + len(("Does b " * 20).strip()) + 3) // 4
    assert r["unused"]["skills"] == ["mine-idle"]
    assert any("disable-model-invocation" in s for s in r["suggestions"])
    assert r["tokens"] == sum(g["tokens"] or 0 for g in r["groups"]) > 0
    assert (cdir / "skills/mine-idle/SKILL.md").read_text().startswith("---\nname: mine-idle")   # nothing was changed


def test_mcp_servers_loaded_and_idle(mx, topic):
    cdir = mx["tmp"] / "claude"
    cdir.mkdir()
    config.update_config(claude_dir=str(cdir))
    cwd = str(mx["ws"] / topic)
    (cdir / ".claude.json").write_text(json.dumps({
        "mcpServers": {"notion": {"type": "http", "url": "https://n.example.com/mcp"},
                       "ads": {"type": "http", "url": "https://a.example.com/mcp"}},
        "projects": {cwd: {"mcpServers": {"blog-db": {"type": "stdio", "command": "blog-db-mcp"}}}}}))
    mcp_auto.record_used(topic, ["notion"], now=time.time() - 3 * 86400)
    r = _audit(mx, topic)
    rows = {s["name"]: s for s in r["mcp"]["servers"]}
    assert all(s["loaded"] for s in rows.values()) and not r["mcp"]["auto"]          # off: everything is loaded
    assert rows["notion"]["last_used_days"] == 3.0 and not rows["notion"]["idle"]
    assert set(r["unused"]["mcp"]) == {"blog-db", "ads"}
    assert any("mcp_auto" in s for s in r["suggestions"])
    config.update_config(mcp_auto=True)                                              # on: only what is used or the topic's
    rows = {s["name"]: s for s in _audit(mx, topic)["mcp"]["servers"]}
    assert {n for n, s in rows.items() if s["loaded"]} == {"notion", "blog-db"}
    assert not any("mcp_auto" in s for s in _audit(mx, topic)["suggestions"])


def test_cli_text_json_and_errors(mx, topic, capsys):
    (mx["ws"] / topic / "CLAUDE.md").write_text("# Blog\n")
    assert cli.main(["context", "audit", "acme/blog"]) == 0
    out = capsys.readouterr().out
    assert "Context audit of projects/acme/topics/blog" in out and "Biggest items" in out
    assert cli.main(["context", "audit", "acme/blog", "--json", "--days", "7"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["days"] == 7 and d["target"] == topic and d["estimate"] == "characters / 4"
    assert cli.main(["context", "audit", "acme/nope"]) == 2
    assert "no such topic" in capsys.readouterr().err
    assert cli.main(["context", "audit", "../../etc"]) == 2


def test_imports_outside_the_workspace_are_sized_not_read_and_loops_end(mx, topic, monkeypatch):
    ws, out = mx["ws"], mx["tmp"] / "outside"
    out.mkdir()
    (out / "big.md").write_text("@deeper.md\n" + "s" * 400)
    (out / "deeper.md").write_text("must not be followed")
    (ws / topic / "link.md").symlink_to(out / "big.md")
    (ws / topic / "a.md").write_text("@b.md\n")
    (ws / topic / "b.md").write_text("@a.md\n")
    (ws / topic / "CLAUDE.md").write_text(f"@{out}/big.md\n@link.md\n@a.md\n")
    read = []
    real = context_audit._read
    monkeypatch.setattr(context_audit, "_read", lambda f: (read.append(f), real(f))[1])
    files = {f["path"]: f for f in _audit(mx, topic)["instructions"]}
    big = files[str((out / "big.md").resolve())]
    assert big["chars"] == (out / "big.md").stat().st_size and "outside" in big["via"]
    assert not any(p.name in ("big.md", "deeper.md") for p in read) and str(out / "deeper.md") not in files
    assert [f for f in files if f.endswith(("/a.md", "/b.md"))].__len__() == 2          # the a <-> b loop ends


def test_agent_target_uses_its_own_mcp_record_and_pins(mx, topic):
    cdir = mx["tmp"] / "claude"
    cdir.mkdir()
    config.update_config(claude_dir=str(cdir), mcp_auto=True)
    (cdir / ".claude.json").write_text(json.dumps({"mcpServers": {"notion": {"type": "http", "url": "https://n.example.com/mcp"},
                                                                  "ads": {"type": "http", "url": "https://a.example.com/mcp"},
                                                                  "crm": {"type": "http", "url": "https://c.example.com/mcp"}}}))
    agent = f"{topic}/agents/writer"
    (mx["ws"] / agent).mkdir(parents=True)
    (mx["ws"] / agent / "agent.json").write_text(json.dumps({"mcp": ["crm"]}))
    mcp_auto.record_used(topic, ["ads"])                      # recorded for the topic, not for the agent
    mcp_auto.record_used(agent, ["notion"])                   # the runner records under the session's path: the agent's
    rows = {s["name"]: s for s in _audit(mx, "acme/blog/writer")["mcp"]["servers"]}
    assert {n for n, s in rows.items() if s["loaded"]} == {"notion", "crm"}
    assert rows["crm"]["pinned"] and rows["notion"]["last_used_days"] is not None and not rows["ads"]["loaded"]
