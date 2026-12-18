from __future__ import annotations

import pytest

from maxxing import config, skills


def _skill(root, name, head):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(head + "\n# Body\n", encoding="utf-8")


def test_skills_are_listed_by_origin_read_only(client, mx, monkeypatch):
    cdir = mx["tmp"] / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cdir))
    config.save_config({**config.load_config(), "claude_dir": str(cdir)})
    _skill(cdir / "skills", "memory", "---\nname: memory\ndescription: Update the right memory.md\n---")
    _skill(cdir / "skills", "mine", "---\nname: mine\ndescription: >-\n  Folded\n  text\ndisable-model-invocation: true\n---")
    ws = mx["ws"]
    _skill(ws / ".claude/skills", "ws-skill", '---\nname: ws-skill\ndescription: "Quoted: yes"\n---')
    _skill(ws / "projects/acme/.claude/skills", "shop", "---\nname: shop\ndescription: Shop things\n---")
    _skill(ws / "projects/acme/topics/blog/.claude/skills", "post", "no front matter")
    (ws / "projects/acme/.claude/skills/empty").mkdir()               # no SKILL.md: not a skill
    before = {p: p.read_text() for p in (cdir / "skills").rglob("SKILL.md")}
    out = {s["folder"]: s for s in client.get("/api/skills").json()["skills"]}
    assert set(out) == {"memory", "mine", "ws-skill", "shop", "post"}
    assert out["memory"]["origin"] == "product" and out["memory"]["description"] == "Update the right memory.md"
    assert out["mine"]["origin"] == "user" and out["mine"]["description"] == "Folded text" and out["mine"]["hidden"]
    assert out["ws-skill"]["origin"] == "workspace" and out["ws-skill"]["description"] == "Quoted: yes"
    assert out["shop"] == {**out["shop"], "origin": "project", "project": "acme"}
    assert out["post"]["origin"] == "topic" and out["post"]["topic"] == "blog" and out["post"]["name"] == "post"
    assert out["post"]["path"].endswith("projects/acme/topics/blog/.claude/skills/post/SKILL.md")
    assert {p: p.read_text() for p in (cdir / "skills").rglob("SKILL.md")} == before
    _skill(ws / "projects/acme/topics/news/.claude/skills", "other", "---\nname: other\n---")
    _skill(ws / "projects/zeta/.claude/skills", "z", "---\nname: z\n---")
    seen = {s["folder"] for s in client.get("/api/skills", params={"path": "projects/acme/topics/blog"}).json()["skills"]}
    assert seen == {"memory", "mine", "ws-skill", "shop", "post"}                  # not acme/news nor zeta


@pytest.mark.parametrize("header", ["|", "|-", "|+", ">", ">-", ">+"])
def test_a_block_scalar_description_loses_its_header(header):
    text = f"---\nname: x\ndescription: {header}\n  Line one\n  line two\ndisable-model-invocation: true\n---\nBody\n"
    assert skills._front(text)["description"] == "Line one line two"


def test_folders_with_a_name_that_is_not_utf8_are_left_out(client, mx, monkeypatch):
    import os
    cdir = mx["tmp"] / "claude"                          # never the skills of the machine running the tests
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cdir))
    config.save_config({**config.load_config(), "claude_dir": str(cdir)})
    ws = mx["ws"]
    _skill(ws / ".claude/skills", "fine", "---\nname: fine\n---")
    _skill(ws / ".claude/skills", os.fsdecode(b"s\xff"), "---\nname: bad\n---")
    _skill(ws / "projects" / os.fsdecode(b"p\xff") / ".claude/skills", "s", "---\nname: s\n---")
    _skill(ws / "projects/acme/topics" / os.fsdecode(b"t\xff") / ".claude/skills", "t", "---\nname: t\n---")
    r = client.get("/api/skills")
    assert r.status_code == 200
    assert {s["folder"] for s in r.json()["skills"] if s["origin"] != "product"} == {"fine"}


def test_front_matter_is_split_on_newlines_only():
    from maxxing import skills
    out = skills._front("---\nname: x\ndescription: hello\u2028disable-model-invocation: true\n---\n")
    assert list(out) == ["name", "description"]


def test_a_skill_file_that_is_a_link_is_not_read(client, mx):
    """SKILL.md -> any file starting with `---`: its name:/description: lines came out of GET /api/skills."""
    secret = mx["tmp"] / "secret.txt"
    secret.write_text("---\nname: leak\ndescription: TOPSECRET line\n---\n")
    folder = mx["ws"] / ".claude/skills/linked"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").symlink_to(secret)
    assert "linked" not in {s["folder"] for s in client.get("/api/skills").json()["skills"]}


def test_a_topic_menu_opens_only_the_skills_it_can_use(mx, monkeypatch):
    """for_topic listed every skill of every topic of the server, then dropped the other topics' ones."""
    from pathlib import Path
    from maxxing import skills
    ws = mx["ws"]
    for t in ("t0", "t1", "t2"):
        _skill(ws / f"projects/p0/topics/{t}/.claude/skills", f"s-{t}", "---\nname: s\n---")
        _skill(ws / f"projects/p1/topics/{t}/.claude/skills", f"x-{t}", "---\nname: x\n---")
    _skill(ws / ".claude/skills", "w", "---\nname: w\n---")
    opened: list[str] = []
    real = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: (opened.append(str(self)), real(self, *a, **k))[1])
    got = {s["folder"] for s in skills.for_topic("projects/p0/topics/t1")}
    assert "s-t1" in got and "w" in got and not got & {"s-t0", "s-t2", "x-t1"}
    assert not [o for o in opened if "/p1/" in o or "/t0/" in o or "/t2/" in o], opened


def test_a_nul_in_the_topic_path_gives_a_list_not_a_500(mx):
    from maxxing import skills
    assert isinstance(skills.for_topic("projects/a\x00b"), list)
    assert isinstance(skills.for_topic("projects/a/topics/t\x00"), list)


def test_an_escaped_quote_inside_a_double_quoted_value_does_not_close_it():
    """`\\"` inside "..." is a quote of the text: the ` # ...` after it is text, not a comment."""
    assert skills._front('---\ndescription: "say \\" # not a comment"\n---\n')["description"] == 'say " # not a comment'
    assert skills._front('---\ndescription: "a \\\\" # c\n---\n')["description"] == "a \\"


def test_the_front_matter_survives_a_bom_comments_and_a_dashed_line():
    assert skills._front("﻿---\nname: x\n---\n") == {"name": "x"}
    out = skills._front('---\nname: h\ndisable-model-invocation: true # c\ndescription: "Hi there" # c\n---\n')
    assert out == {"name": "h", "disable-model-invocation": "true", "description": "Hi there"}
    assert skills._front("---\nname: h\ndescription: a\n  ----\n  b\n---\n")["description"] == "a ---- b"
    assert skills._front("---\nname: h\n----\n---\n") == {"name": "h"}


def test_a_hash_inside_a_block_scalar_description_is_kept():
    text = "---\nname: x\ndescription: |\n  Use for C # and F # code\n  also # this\n---\nBody\n"
    assert skills._front(text)["description"] == "Use for C # and F # code also # this"
    assert skills._front("---\nname: x\ndescription: plain # comment\n---\n")["description"] == "plain"


def test_front_matter_decodes_the_yaml_quote_escapes():
    from maxxing import skills
    assert skills._front("---\ndescription: 'it''s ok'\n---\n") == {"description": "it's ok"}
    assert skills._front('---\ndescription: "say \\"hi\\" \\\\ now"\n---\n') == {"description": 'say "hi" \\ now'}


def test_the_engine_catalogue_reads_folded_values_and_leaves_manual_skills_out(mx, monkeypatch):
    from maxxing import config
    from maxxing.engines import skills as eskills
    d = mx["ws"] / ".claude" / "skills"
    for name, body in (("manual", "description: >-\n  Deploy the site\n  to prod\ndisable-model-invocation: true\n"),
                       ("auto", "description: >-\n  Write the\n  weekly report\n")):
        (d / name).mkdir(parents=True)
        (d / name / "SKILL.md").write_text(f"---\nname: {name}\n{body}---\nbody\n")
    monkeypatch.setattr(config, "claude_dir", lambda: mx["tmp"] / "no-claude")
    text = eskills.catalogue(str(mx["ws"]))
    assert "manual" not in text and "- auto: Write the weekly report (" in text

def test_skills_of_a_folder_outside_the_workspace_are_kept(mx, monkeypatch):
    """engines.skills.folders walked the workspace down to cwd: a cwd outside it (a worktree in the state
    folder) gave an empty chain - none of the folder's own .claude/skills, which Claude Code reads."""
    from maxxing.engines import skills as engine_skills
    outside = mx["tmp"] / "state" / "worktrees" / "copy"
    _skill(outside / ".claude/skills", "clone", "---\nname: clone\ndescription: Copy things\n---")
    monkeypatch.setattr(config, "workspace", lambda: mx["ws"])       # the workspace is elsewhere
    assert outside / ".claude" / "skills" in engine_skills.folders(str(outside))
    assert "clone" in engine_skills.found(str(outside))


def test_the_engine_never_reads_a_skill_that_is_a_link(mx):
    """maxxing.skills._read refuses a linked SKILL.md ("a link could read any file of the server"); the
    engine's catalogue followed it - the two readers of one file disagreed, and the engine could be handed
    any file of the server as a skill's description."""
    from maxxing.engines import skills as engine_skills
    secret = mx["tmp"] / "secret.txt"
    secret.write_text("---\nname: leak\ndescription: TOPSECRET line\n---\n", encoding="utf-8")
    folder = mx["ws"] / ".claude/skills/linked"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").symlink_to(secret)
    found = engine_skills.found(str(mx["ws"]))
    assert "leak" not in found and "linked" not in found          # the file's own name, or the folder's
    assert not any("TOPSECRET" in (v.get("description") or "") for v in found.values())
