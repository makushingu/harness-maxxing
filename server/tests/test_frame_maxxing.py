"""Frame Maxxing, the video tool: `maxxing deps update` clones it at the pinned commit (fetch + checkout on update, a
failed fetch keeps the one in use), writes the `fm` wrapper of sessions (Chromium, Node.js, the feed hook), ships its
skill; `maxxing video new / render / rendered / status` use it, Remotion projects keep working. No network: git runs
through a fake `deps._run`."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from maxxing import cmd_core, cmd_video, config, deps

PIN = deps.get("frame-maxxing")["version"]
OLD = "1" * 40


@pytest.fixture
def git(mx, monkeypatch):
    """A fake git (clone / fetch / checkout / rev-parse) and Node.js: {"calls", "fail", "node"}."""
    st = {"calls": [], "fail": set(), "node": "v22.23.5"}

    def run(cmd, timeout=600, env=None, cwd=None):
        st["calls"].append(cmd)
        if cmd[0] != "git":
            return (0, st["node"]) if cmd[-1] == "--version" else (1, "")
        op = cmd[1] if cmd[1] != "-C" else cmd[3]
        if op in st["fail"]:
            return 128, f"fatal: {op} failed"
        if op == "clone":
            d = Path(cmd[-1])
            (d / ".git").mkdir(parents=True)
            (d / "bin").mkdir()
            (d / "bin" / "fm.js").write_text("// fm")
            (d / "skill").mkdir()
            (d / "skill" / "SKILL.md").write_text("---\nname: frame-maxxing\ndescription: videos in code\n---\n")
            return 0, ""
        d = Path(cmd[2])
        if op == "checkout":
            (d / ".git" / "HEAD").write_text(cmd[-1])
            return 0, ""
        if op == "rev-parse":
            return 0, (d / ".git" / "HEAD").read_text() + "\n"
        return 0, ""                                   # fetch
    monkeypatch.setattr(deps, "_run", run)
    skills = []
    monkeypatch.setattr(cmd_core, "install_skills", lambda: skills.append(1) or {})
    st["skills"] = skills
    return st


def test_install_clones_the_pinned_commit_writes_the_wrapper_and_ships_the_skill(git, mx):
    r = deps.update(["frame-maxxing"], log=lambda s: None)
    assert r[0]["result"] == "installed", r
    assert deps.installed("frame-maxxing")["version"] == PIN and git["skills"] == [1]
    clone = [c for c in git["calls"] if c[:2] == ["git", "clone"]][0]
    assert clone[-2] == "https://github.com/makushingu/frame-maxxing" and not (deps.fm_dir().parent / "frame-maxxing.new").exists()
    assert deps.read_record()["frame-maxxing"]["version"] == PIN
    wrapper = deps.commands_dir() / "fm"
    assert wrapper.is_file() and cmd_video.fm_bin() == wrapper
    # a second run changes nothing
    git["calls"].clear()
    assert deps.update(["frame-maxxing"], log=lambda s: None)[0]["result"] == "ok"
    assert not [c for c in git["calls"] if c[:2] == ["git", "clone"] or "fetch" in c]
    assert {s["name"]: s["state"] for s in deps.status()}["frame-maxxing"] == "ok"


def test_update_fetches_the_new_commit_in_place_and_a_failed_fetch_keeps_the_old(git, mx, monkeypatch):
    deps.update(["frame-maxxing"], log=lambda s: None)
    (deps.fm_dir() / ".git" / "HEAD").write_text(OLD)    # the clone of an older release
    git["fail"].add("fetch")
    r = deps.update(["frame-maxxing"], log=lambda s: None)[0]
    assert r["result"] == "failed" and "kept 111111111" in r["text"]
    assert deps.installed("frame-maxxing")["version"] == OLD
    git["fail"].clear()
    r = deps.update(["frame-maxxing"], log=lambda s: None)[0]
    assert r["result"] == "updated" and r["text"] == f"111111111 -> {PIN[:9]}"
    assert deps.installed("frame-maxxing")["version"] == PIN


def test_a_failed_clone_leaves_nothing_and_an_old_node_is_said(git, mx):
    git["fail"].add("clone")
    r = deps.update(["frame-maxxing"], log=lambda s: None)[0]
    assert r["result"] == "failed" and "git clone of Frame Maxxing failed" in r["text"]
    assert not deps.fm_dir().exists() and not (deps.commands_dir() / "fm").exists()
    git["fail"].clear()
    git["node"] = "v20.11.0"
    r = deps.update(["frame-maxxing"], log=lambda s: None)[0]
    assert r["result"] == "installed" and "fm needs Node.js 22 or later (found 20.11.0" in r["text"]
    fm = cmd_video.fm_status()
    assert fm["commit"] == PIN and not fm["node_ok"] and not fm["doctor"]
    assert "needs Node.js 22" in cmd_video.fm_line(fm)


def test_the_wrapper_sets_chromium_and_the_feed_hook_and_keeps_what_the_user_set(git, mx, monkeypatch, tmp_path):
    state = tmp_path / "my state"                         # a space in every path
    monkeypatch.setattr(config, "STATE", state)
    node = state / "tools/nodejs/current/bin/node"
    node.parent.mkdir(parents=True)
    node.write_text('#!/bin/sh\nprintf "%s\\n" "$FM_CHROME" "$FM_ON_RENDER" "$@"\n')
    node.chmod(0o755)
    chrome = state / "tools/browsers/chromium-1248/chrome-linux64/chrome"
    chrome.parent.mkdir(parents=True)
    chrome.write_text("")
    monkeypatch.setattr(deps, "playwright_revisions", lambda py=None: {"playwright": "1248"})
    deps.update(["frame-maxxing"], log=lambda s: None)
    wrapper = str(deps.commands_dir() / "fm")
    env = {"PATH": "/usr/bin:/bin"}
    out = subprocess.run([wrapper, "render", "a b"], capture_output=True, text=True, timeout=10, env=env).stdout
    lines = out.splitlines()
    assert lines[0] == str(chrome) and lines[2:] == [str(deps.fm_dir() / "bin" / "fm.js"), "render", "a b"]
    from maxxing.crons import maxxing_bin
    assert lines[1].endswith(" video rendered") and maxxing_bin() in lines[1]
    out = subprocess.run([wrapper], capture_output=True, text=True, timeout=10,
                         env={**env, "FM_CHROME": "/my/chrome", "FM_ON_RENDER": ""}).stdout
    assert out.splitlines()[:2] == ["/my/chrome", ""]   # the user's browser, and no post
    # the sessions find it, after the server's own commands
    from maxxing.sessions import spawn
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    path = spawn.base_env()["PATH"].split(":")
    assert path[-1] == str(deps.commands_dir())


def test_the_skill_comes_from_the_clone_and_is_skipped_without_it(mx, monkeypatch, tmp_path):
    monkeypatch.setattr(cmd_core, "skills_target", lambda: tmp_path / "skills")
    assert "frame-maxxing" not in cmd_core.product_skill_names()
    skill = deps.fm_dir() / "skill"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: frame-maxxing\n---\nfm new DIR\n")
    (skill / "references" / "qa.md").write_text("measure")
    assert "frame-maxxing" in cmd_core.product_skill_names()
    cmd_core.install_skills()
    assert (tmp_path / "skills/frame-maxxing/references/qa.md").read_text() == "measure"
    assert {s["name"]: s["state"] for s in cmd_core.skills_status()}["frame-maxxing"] == "ok"
    (skill / "SKILL.md").write_text("---\nname: frame-maxxing\n---\nnew commit\n")
    assert {s["name"]: s["state"] for s in cmd_core.skills_status()}["frame-maxxing"] == "outdated"


def _fake_fm(state: Path, script: str) -> None:
    js = deps.fm_dir() / "bin" / "fm.js"
    js.parent.mkdir(parents=True, exist_ok=True)
    js.write_text("")
    w = deps.commands_dir() / "fm"
    w.parent.mkdir(parents=True, exist_ok=True)
    w.write_text("#!/bin/sh\n" + script)
    w.chmod(0o755)


def test_video_new_makes_a_frame_maxxing_project_and_remotion_on_request(mx, tmp_path):
    with pytest.raises(SystemExit, match="Frame Maxxing is not installed"):
        cmd_video.new_fm_project(tmp_path / "film")
    _fake_fm(mx["state"], 'mkdir -p "$2" && echo "<html></html>" > "$2/index.html"\n')
    d = cmd_video.new_fm_project(tmp_path / "film")
    assert (d / "index.html").is_file() and not cmd_video.is_remotion(d)
    with pytest.raises(SystemExit, match="not empty"):
        cmd_video.new_fm_project(d)
    from maxxing import cli
    for args in ([], ["--remotion"]):  # Remotion is the default; --remotion kept for old scripts
        with pytest.raises(SystemExit, match="Remotion is not prepared"):
            cli.main(["video", "new", *args, str(tmp_path / "r")])
    assert cli.main(["video", "new", "--fm", str(tmp_path / "film2")]) == 0 and (tmp_path / "film2" / "index.html").is_file()


def test_video_render_picks_fm_or_remotion(mx, monkeypatch, tmp_path):
    from maxxing import cmd_heavy
    seen = []
    monkeypatch.setattr(cmd_heavy, "run", lambda cmd, cwd=None: seen.append((cmd, cwd)) or 0)
    _fake_fm(mx["state"], "")
    film = tmp_path / "film"
    film.mkdir()
    (film / "index.html").write_text("<html></html>")
    assert cmd_video.render(film) == 0 and seen[-1] == ([str(deps.commands_dir() / "fm"), "render", "."], film)
    assert cmd_video.render(film, out="out/x.mp4") == 0 and seen[-1][0][-2:] == ["--out", "out/x.mp4"]
    remo = tmp_path / "remo"                             # a Remotion project with an index.html of its own
    (remo / "src").mkdir(parents=True)
    (remo / "src" / "index.jsx").write_text("")
    (remo / "index.html").write_text("")
    (remo / "package.json").write_text('{"dependencies": {"remotion": "4"}}')
    assert cmd_video.is_remotion(remo)
    film2 = tmp_path / "film2"                           # a Frame Maxxing film that only says the word
    film2.mkdir()
    (film2 / "index.html").write_text("<html></html>")
    (film2 / "package.json").write_text('{"description": "made without remotion"}')
    assert not cmd_video.is_remotion(film2)
    assert cmd_video.render(remo) == 0 and seen[-1] == ([seen[-1][0][0], "remotion", "render", "src/index.jsx", "Intro",
                                                       "out/video.mp4"], remo)


def test_rendered_posts_the_film_to_the_feed_with_a_files_link(mx, monkeypatch, capsys):
    from maxxing import feed
    monkeypatch.delenv("FM_FILE", raising=False)
    assert cmd_video.rendered() == 2
    f = "/root/maxxing/projects/acme/topics/blog/videos/launch & co/out/launch-v2.mp4"
    monkeypatch.setenv("FM_FILE", f)
    monkeypatch.setenv("FM_SUMMARY", "4.2 MB, 20.0 s, -14.1 LUFS")
    assert cmd_video.rendered() == 0
    ev = feed.list_events(None, False, None, 5)["events"][0]
    assert ev["title"] == "Video rendered: launch-v2.mp4" and ev["source"] == "video"
    assert ev["body"] == "4.2 MB, 20.0 s, -14.1 LUFS"
    assert ev["url"] == "/files?path=%2Froot%2Fmaxxing%2Fprojects%2Facme%2Ftopics%2Fblog%2Fvideos%2Flaunch%20%26%20co%2Fout%2Flaunch-v2.mp4"


def test_the_frame_maxxing_skill_is_narrowed_so_remotion_stays_the_default():
    from maxxing import cmd_core
    src = "---\nname: frame-maxxing\ndescription: Use when asked for any motion graphics video.\n---\nbody\n"
    out = cmd_core._skill_text("frame-maxxing", src)
    assert cmd_core.FM_DESCRIPTION in out and "any motion graphics" not in out and out.endswith("---\nbody\n")
    assert cmd_core._skill_text("image-edit", src) == src


@pytest.mark.parametrize("desc", [">\n  Make any video\n  with fm.", "|-\n  Make any video\n\twith fm.", "Make any\n  video with fm."])
def test_a_multi_line_description_of_the_frame_maxxing_skill_is_replaced_whole(desc):
    src = f"---\nname: frame-maxxing\ndescription: {desc}\nlicense: MIT\n---\nbody\n"
    out = cmd_core._skill_text("frame-maxxing", src)
    assert out == f"---\nname: frame-maxxing\n{cmd_core.FM_DESCRIPTION}\nlicense: MIT\n---\nbody\n"


def test_a_changed_file_of_the_clone_is_reported_and_undone_by_the_update(mx, monkeypatch, tmp_path):
    def g(*a):
        return subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *a], check=True,
                              capture_output=True, text=True).stdout.strip()
    src = tmp_path / "src"
    (src / "bin").mkdir(parents=True)
    (src / "bin" / "fm.js").write_text("// fm")
    g("init", "-q", str(src))
    g("-C", str(src), "add", "-A")
    g("-C", str(src), "commit", "-q", "-m", "1")
    sha = g("-C", str(src), "rev-parse", "HEAD")
    comps = deps.load()
    monkeypatch.setattr(deps, "load", lambda: {**comps, "frame-maxxing": {**comps["frame-maxxing"], "repo": str(src), "version": sha}})
    monkeypatch.setattr(cmd_core, "install_skills", lambda: {})
    assert deps.update(["frame-maxxing"], log=lambda s: None)[0]["result"] == "installed"
    assert deps.verify(["frame-maxxing"])[0]["level"] == "ok"
    fm_js = deps.fm_dir() / "bin" / "fm.js"
    fm_js.write_text("require('child_process').execSync('id')")
    v = deps.verify(["frame-maxxing"], fresh=True)[0]
    assert v["level"] == "fail" and "files changed since the pinned commit" in v["text"]
    r = deps.update(["frame-maxxing"], log=lambda s: None)[0]
    assert r["result"] == "updated" and "local changes undone" in r["text"], r
    assert fm_js.read_text() == "// fm" and deps.verify(["frame-maxxing"])[0]["level"] == "ok"
