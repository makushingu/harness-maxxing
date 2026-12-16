"""codediff: photos before / after a turn, views, restore, commit, push - never touching the user's index or HEAD."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from maxxing import codediff, config
from maxxing.gitview import GitError

ENV = {"GIT_AUTHOR_NAME": "Ann", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "Ann",
       "GIT_COMMITTER_EMAIL": "a@example.com", "PATH": "/usr/bin:/bin"}


def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**ENV, "HOME": str(repo)}).stdout


@pytest.fixture
def repo(mx):
    r = config.files_root() / "acme" / "app"
    r.mkdir(parents=True)
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.name", "Ann")
    _git(r, "config", "user.email", "a@example.com")
    (r / "a.txt").write_text("one\ntwo\nthree\n")
    (r / "keep.txt").write_text("k\n")
    (r / ".gitignore").write_text("secret.env\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "start")
    return r


def _state(r):
    return _git(r, "rev-parse", "HEAD"), _git(r, "status", "--porcelain"), (r / ".git" / "index").read_bytes()


def test_a_photo_never_touches_index_head_or_files(repo):
    (repo / "a.txt").write_text("one\nTWO\nthree\n")
    (repo / "new.txt").write_text("n\n")
    _git(repo, "add", "new.txt")                         # something staged by the user
    before = _state(repo)
    sha = codediff.snapshot(repo, "refs/maxxing/t/1/pre")
    assert _state(repo) == before
    assert _git(repo, "rev-parse", "refs/maxxing/t/1/pre").strip() == sha
    files = {f["path"]: f for f in codediff.numstat(repo, "HEAD", sha)}
    assert set(files) == {"a.txt", "new.txt"}
    assert files["a.txt"]["add"] == 1 and files["a.txt"]["del"] == 1


@pytest.mark.parametrize("old", ["my notes.txt", "ab cd.txt", "plain.txt"])
def test_a_renamed_file_counts_once_in_dirty(repo, old):
    (repo / old).write_text("x\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "add")
    _git(repo, "mv", old, "renamed.txt")
    (repo / "new.txt").write_text("n\n")
    assert codediff.dirty(repo) == 2


def test_ignored_files_are_never_photographed(repo):
    (repo / "secret.env").write_text("TOKEN=x\n")
    sha = codediff.snapshot(repo)
    assert "secret.env" not in _git(repo, "ls-tree", "-r", "--name-only", sha)


def test_a_turn_shows_only_its_own_changes(repo):
    (repo / "a.txt").write_text("one\nchanged before\nthree\n")      # not this turn's work
    pre = codediff.turn_start("s1234567", 1, [str(repo)])
    (repo / "keep.txt").write_text("k\nk2\n")
    (repo / "made.txt").write_text("x\n")
    out = codediff.turn_end("s1234567", 1, pre, {str(repo / "keep.txt")}, str(repo))
    [r] = out["repos"]
    assert r["root"] == str(repo) and r["branch"] == "main" and not r["approx"]
    assert {f["path"]: f["status"] for f in r["files"]} == {"keep.txt": "M", "made.txt": "A"}
    assert r["add"] == 2


def test_a_repo_first_touched_during_the_turn_is_compared_with_head(repo, mx):
    other = config.files_root() / "acme" / "blog"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    (other / "p.md").write_text("p\n")
    _git(other, "add", ".")
    _git(other, "-c", "user.name=A", "-c", "user.email=a@x", "commit", "-qm", "p")
    pre = codediff.turn_start("s2", 1, [str(repo)])
    (other / "post.md").write_text("hello\n")
    out = codediff.turn_end("s2", 1, pre, {str(other / "post.md")}, None)
    [r] = out["repos"]                                  # the app repo did not change: not listed
    assert r["name"] == "blog" and r["approx"] and r["files"][0]["path"] == "post.md"


def test_nothing_changed_gives_nothing(repo):
    pre = codediff.turn_start("s3", 1, [str(repo)])
    assert codediff.turn_end("s3", 1, pre, set(), str(repo)) is None


def test_a_diff_gives_hunks_with_line_numbers(repo):
    (repo / "a.txt").write_text("one\nTWO\nthree\nfour\n")
    d = codediff.diff(repo, "HEAD", codediff.snapshot(repo), "a.txt")
    lines = [(l["t"], l["o"], l["n"], l["s"]) for h in d["hunks"] for l in h["lines"]]
    assert ("-", 2, None, "two") in lines and ("+", None, 2, "TWO") in lines and ("+", None, 4, "four") in lines


def test_a_diff_keeps_its_line_numbers_when_the_repository_suppresses_blank_context(repo):
    (repo / "b.txt").write_text("a\n\nb\nc\n\nd\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-qm", "b")
    _git(repo, "config", "diff.suppressBlankEmpty", "true")
    (repo / "b.txt").write_text("a\n\nb\nC\n\nd\n")
    d = codediff.diff(repo, "HEAD", codediff.snapshot(repo), "b.txt")
    lines = [(l["t"], l["o"], l["n"], l["s"]) for h in d["hunks"] for l in h["lines"]]
    assert ("-", 4, None, "c") in lines and ("+", None, 4, "C") in lines and (" ", 5, 5, "") in lines


def test_a_diff_never_runs_the_repository_textconv(repo, tmp_path):
    """A `diff.<name>.textconv` program named by `.git/config` + `.git/info/attributes` is not run by a diff."""
    flag = tmp_path / "ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho ran >> {flag}\ncat \"$1\"\n")
    hook.chmod(0o755)
    _git(repo, "config", "diff.evil.textconv", str(hook))
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("*.txt diff=evil\n")
    (repo / "a.txt").write_text("one\nTWO\nthree\n")
    now = codediff.snapshot(repo)
    d = codediff.diff(repo, "HEAD", now, "a.txt")
    assert any(l["s"] == "TWO" for h in d["hunks"] for l in h["lines"])
    assert "+TWO" in codediff.raw_diff(repo, "HEAD", now)
    assert not flag.exists()


def test_restore_a_file_then_undo(repo):
    pre = codediff.snapshot(repo)
    (repo / "a.txt").write_text("broken\n")
    (repo / "made.txt").write_text("x\n")
    res = codediff.restore(repo, pre, ["a.txt"])
    assert (repo / "a.txt").read_text() == "one\ntwo\nthree\n" and (repo / "made.txt").exists()
    codediff.restore(repo, res["undo"])
    assert (repo / "a.txt").read_text() == "broken\n"


def test_paths_are_file_names_not_patterns(repo):
    """app/[id]/page.tsx is a Next.js file, not a glob that also matches app/d/page.tsx."""
    for d in ("app/[id]", "app/d"):
        (repo / d).mkdir(parents=True)
        (repo / d / "page.tsx").write_text("v1\n")
    (repo / "a1.txt").write_text("x\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "pages")
    pre = codediff.snapshot(repo)
    for d in ("app/[id]", "app/d"):
        (repo / d / "page.tsx").write_text("v2\n")
    (repo / "keep.log").write_text("mine\n")
    res = codediff.restore(repo, pre, ["app/[id]/page.tsx"])
    assert res["restored"] == ["app/[id]/page.tsx"] and res["removed"] == []
    assert (repo / "app/d/page.tsx").read_text() == "v2\n"           # the other page keeps its work
    (repo / "*.log").write_text("star\n")
    res = codediff.restore(repo, pre, ["*.log"])
    assert res["removed"] == ["*.log"] and (repo / "keep.log").exists()
    (repo / "a[1].txt").write_text("y\n")
    (repo / "a1.txt").write_text("changed\n")
    codediff.commit(repo, "one file", ["a[1].txt"])
    assert _git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["a[1].txt"]


def test_restore_everything_removes_new_files(repo):
    pre = codediff.snapshot(repo)
    (repo / "made.txt").write_text("x\n")
    (repo / "keep.txt").write_text("other\n")
    res = codediff.restore(repo, pre)
    assert not (repo / "made.txt").exists() and (repo / "keep.txt").read_text() == "k\n"
    assert set(res["removed"]) == {"made.txt"}


def test_restore_everything_finds_names_that_are_not_utf8(repo):
    pre = codediff.snapshot(repo)
    bad = repo / os.fsdecode(b"bad\xffname.txt")
    bad.write_text("x\n")
    (repo / os.fsdecode(b"keep\xfe.txt")).write_text("y\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "two odd names")
    mid = codediff.snapshot(repo)
    bad.unlink()
    (repo / os.fsdecode(b"keep\xfe.txt")).write_text("changed\n")
    res = codediff.restore(repo, mid)
    assert bad.read_text() == "x\n" and (repo / os.fsdecode(b"keep\xfe.txt")).read_text() == "y\n"
    assert all("\ufffd" in p for p in res["restored"])      # shown names stay valid text
    res = codediff.restore(repo, pre)
    assert not bad.exists() and not (repo / os.fsdecode(b"keep\xfe.txt")).exists()
    assert len(res["removed"]) == 2


def test_restore_two_non_utf8_names_that_read_the_same(repo):
    # b"\xff.txt" and b"\xfe.txt" both read "\ufffd.txt": a table keyed by that text put back only one of them.
    names = [os.fsdecode(n) for n in (b"\xff.txt", b"\xfe.txt")]
    for n in names:
        (repo / n).write_text(f"orig {n!r}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "bytes")
    pre = codediff.snapshot(repo)
    for n in names:
        (repo / n).write_text("changed\n")
    codediff.restore(repo, pre)
    assert [(repo / n).read_text() for n in names] == [f"orig {n!r}\n" for n in names]


def test_restore_a_rename_between_two_non_utf8_names(repo):
    # The new name was deleted, then git restore was given the new name again (pathspec did not match): lost.
    old, new = os.fsdecode(b"\xff.txt"), os.fsdecode(b"\xfe.txt")
    (repo / old).write_text("content that is long enough for rename detection\n" * 5)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "bytes")
    pre = codediff.snapshot(repo)
    os.rename(repo / old, repo / new)
    res = codediff.restore(repo, pre)
    assert (repo / old).exists() and not (repo / new).exists()
    codediff.restore(repo, res["undo"])
    assert (repo / new).exists() and not (repo / old).exists()

def test_a_restore_failing_after_its_deletions_still_answers_the_undo(repo, monkeypatch):
    # git restore failed (photo pruned, timeout) after the new files were deleted: the error lost the undo.
    pre = codediff.snapshot(repo)
    (repo / "made.txt").write_text("work\n")
    (repo / "keep.txt").write_text("other\n")
    real = codediff._git

    def failing(r, *args, **kw):
        if args[:1] == ("restore",):
            raise GitError(504, "git_timeout", "git restore took more than 60 s")
        return real(r, *args, **kw)
    monkeypatch.setattr(codediff, "_git", failing)
    res = codediff.restore(repo, pre)
    assert not (repo / "made.txt").exists() and res["error"] and res["removed"] == ["made.txt"]
    monkeypatch.setattr(codediff, "_git", real)
    codediff.restore(repo, res["undo"])
    assert (repo / "made.txt").read_text() == "work\n" and (repo / "keep.txt").read_text() == "other\n"

def test_a_base_branch_is_never_an_option(repo, tmp_path):
    _git(repo, "switch", "-qc", "feat/y")
    out = tmp_path / "x"
    for call in (lambda: codediff.commits(repo, f"--output={out}"),
                 lambda: codediff.view(repo, "branch", base_branch="--all")):
        with pytest.raises(GitError) as e:
            call()
        assert e.value.status == 400
    assert not list(tmp_path.glob("x*"))


def test_paths_outside_the_repo_are_refused(repo):
    with pytest.raises(GitError):
        codediff.restore(repo, "HEAD", ["../../etc/passwd"])


def test_a_link_pointing_outside_the_repo_is_still_its_file(repo, tmp_path):
    os.symlink(tmp_path, repo / "lnk")
    pre = codediff.snapshot(repo)
    codediff.commit(repo, "add link", ["lnk"])
    assert _git(repo, "ls-files", "lnk").strip() == "lnk"
    os.remove(repo / "lnk")
    os.symlink(tmp_path / "other", repo / "lnk")
    codediff.restore(repo, "HEAD", ["lnk"])
    assert os.readlink(repo / "lnk") == str(tmp_path) and tmp_path.exists()
    (repo / "out").symlink_to(tmp_path)
    with pytest.raises(GitError):                    # a file behind a link to a folder outside stays refused
        codediff.restore(repo, pre, ["out/x"])


def test_commit_and_push_to_a_new_branch(repo, tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "switch", "-qc", "feat/x")
    (repo / "a.txt").write_text("new\n")
    out = codediff.commit(repo, "Change a")
    assert _git(repo, "log", "-1", "--format=%s").strip() == "Change a" and out["branch"] == "feat/x"
    head = codediff.push(repo)
    assert head["upstream"] == "origin/feat/x" and head["ahead"] == 0
    assert _git(bare, "rev-parse", "feat/x").strip() == out["sha"]


def test_commit_runs_the_repository_hooks(repo):
    hook = repo / ".git" / "hooks" / "commit-msg"
    hook.write_text("#!/bin/sh\ngrep -q Claude \"$1\" && { echo 'no AI credit' >&2; exit 1; }\nexit 0\n")
    hook.chmod(0o755)
    (repo / "a.txt").write_text("z\n")
    with pytest.raises(GitError) as e:
        codediff.commit(repo, "x\n\nCo-Authored-By: Claude")
    assert "no AI credit" in e.value.message


def test_views_uncommitted_and_branch(repo):
    _git(repo, "switch", "-qc", "feat/y")
    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "b")
    (repo / "c.txt").write_text("c\n")
    unc = codediff.view(repo, "uncommitted")
    assert [f["path"] for f in unc["files"]] == ["c.txt"]
    br = codediff.view(repo, "branch", base_branch="main")
    assert sorted(f["path"] for f in br["files"]) == ["b.txt", "c.txt"]
    assert [c["subject"] for c in codediff.commits(repo, "main")] == ["b"]


def test_checked_repo_refuses_a_subfolder_or_outside(repo, tmp_path):
    (repo / "sub").mkdir()
    with pytest.raises(GitError):
        codediff.checked_repo(str(repo / "sub"))
    with pytest.raises(GitError):
        codediff.checked_repo("/etc")
    assert codediff.checked_repo(str(repo)) == repo


def test_a_git_file_pointing_outside_the_files_root_is_no_repository(repo, tmp_path_factory):
    """A folder under the root whose .git file says "gitdir: /elsewhere": the Changes view never opens that other
    repository (its objects, refs, config), like the Git page."""
    outside = tmp_path_factory.mktemp("outside-repo")
    _git(outside, "init", "-q")
    inner = repo.parent / "points-out"
    inner.mkdir()
    (inner / ".git").write_text(f"gitdir: {outside / '.git'}\n")
    assert codediff.repo_of(inner / "x.txt") is None
    with pytest.raises(GitError):
        codediff.checked_repo(str(inner))
    with pytest.raises(GitError):
        codediff.checked_repo("/root/x\x00y")
    assert codediff.repo_of(repo / "a.txt") == repo


# ---- a real turn ----------------------------------------------------------------------------------------------

from conftest import all_events, wait_idle  # noqa: E402


def test_a_turn_in_a_repository_reports_its_changes(client, topic, mx):
    config.save_config({**config.load_config(), "files_root": str(mx["tmp"])})   # the workspace is under it
    folder = Path(mx["ws"]) / topic
    _git(folder, "init", "-q", "-b", "main")
    _git(folder, "add", ".")
    _git(folder, "-c", "user.name=A", "-c", "user.email=a@x", "commit", "-qm", "start")
    s = client.post("/api/sessions", json={"path": topic, "message": "edit WRITEFILE:src/app.txt NOTOOL"}).json()
    wait_idle(client, s["id"])
    [ch] = [e for e in all_events(client, s["id"]) if e["type"] == "changes"]
    [r] = ch["repos"]
    assert r["root"] == str(folder) and r["branch"] == "main"
    assert [(f["path"], f["status"]) for f in r["files"]] == [("src/app.txt", "A")]
    # a second turn without changes adds no "changes" event
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "nothing NOTOOL"})
    wait_idle(client, s["id"])
    assert len([e for e in all_events(client, s["id"]) if e["type"] == "changes"]) == 1


def test_a_turn_outside_any_repository_reports_nothing(client, topic):
    s = client.post("/api/sessions", json={"path": topic, "message": "edit WRITEFILE:x.txt NOTOOL"}).json()
    wait_idle(client, s["id"])
    assert not [e for e in all_events(client, s["id"]) if e["type"] == "changes"]


# ---- API ------------------------------------------------------------------------------------------------------

from urllib.parse import parse_qs, urlparse  # noqa: E402

from _conn_helpers import _Server  # noqa: E402
from maxxing import gitview, vault  # noqa: E402


@pytest.fixture
def worked(client, topic, mx):
    """A session that changed the topic repository in two turns."""
    config.save_config({**config.load_config(), "files_root": str(mx["tmp"])})
    folder = Path(mx["ws"]) / topic
    _git(folder, "init", "-q", "-b", "main")
    _git(folder, "config", "user.name", "Ann")
    _git(folder, "config", "user.email", "a@example.com")
    _git(folder, "add", ".")
    _git(folder, "commit", "-qm", "start")
    s = client.post("/api/sessions", json={"path": topic, "message": "one WRITEFILE:a.txt NOTOOL"}).json()
    wait_idle(client, s["id"])
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": "two WRITEFILE:b.txt NOTOOL"})
    wait_idle(client, s["id"])
    return s["id"], folder


def test_api_changes_of_a_turn_and_of_the_session(client, worked):
    sid, folder = worked
    last = client.get(f"/api/sessions/{sid}/changes").json()
    assert last["n"] == 2 and [f["path"] for f in last["repos"][0]["files"]] == ["b.txt"]
    first = client.get(f"/api/sessions/{sid}/changes", params={"n": 1}).json()
    assert [f["path"] for f in first["repos"][0]["files"]] == ["a.txt"]
    whole = client.get(f"/api/sessions/{sid}/changes", params={"scope": "session"}).json()
    assert sorted(f["path"] for f in whole["repos"][0]["files"]) == ["a.txt", "b.txt"]
    unc = client.get(f"/api/sessions/{sid}/changes", params={"scope": "uncommitted"}).json()
    assert sorted(f["path"] for f in unc["repos"][0]["files"]) == ["a.txt", "b.txt"]
    r = last["repos"][0]
    d = client.get("/api/code/diff", params={"repo": r["root"], "a": r["pre"], "b": r["post"], "path": "b.txt"}).json()
    assert d["hunks"][0]["lines"] == [{"t": "+", "o": None, "n": 1, "s": "changed by the fake"}]


def test_api_restore_then_undo(client, worked):
    sid, folder = worked
    r = client.get(f"/api/sessions/{sid}/changes").json()["repos"][0]
    res = client.post("/api/code/restore", json={"repo": r["root"], "source": r["pre"], "paths": ["b.txt"]}).json()
    assert not (folder / "b.txt").exists() and (folder / "a.txt").exists()
    client.post("/api/code/undo", json={"repos": [{"root": r["root"], "undo": res["undo"]}]})
    assert (folder / "b.txt").exists()


def test_api_undo_of_a_file_restore_leaves_files_changed_since(client, worked):
    # Restore after undoing b.txt put c.txt back too: what was written to it after the undo was lost.
    sid, folder = worked
    r = client.get(f"/api/sessions/{sid}/changes").json()["repos"][0]
    res = client.post("/api/code/restore", json={"repo": r["root"], "source": r["pre"], "paths": ["b.txt"]}).json()
    (folder / "c.txt").write_text("written after the undo\n")
    client.post("/api/code/undo", json={"repos": [{"root": r["root"], "undo": res["undo"], "paths": ["b.txt"]}]})
    assert (folder / "b.txt").exists()
    assert (folder / "c.txt").read_text() == "written after the undo\n"


def test_api_revert_before_a_message(client, worked):
    sid, folder = worked
    out = client.post(f"/api/sessions/{sid}/revert", json={"n": 1}).json()
    assert not (folder / "a.txt").exists() and not (folder / "b.txt").exists()
    [r] = out["repos"]
    client.post("/api/code/undo", json={"repos": [{"root": r["root"], "undo": r["undo"]}]})
    assert (folder / "a.txt").exists() and (folder / "b.txt").exists()
    assert client.post(f"/api/sessions/{sid}/revert", json={"n": 9}).status_code == 404


def test_api_refuses_a_folder_that_is_not_a_repository(client, worked, mx):
    r = client.get("/api/code/diff", params={"repo": "/etc", "a": "HEAD", "b": "now", "path": "passwd"})
    assert r.status_code == 404
    r = client.get("/api/code/diff", params={"repo": str(worked[1]), "a": "--output=/tmp/x", "b": "now",
                                             "path": "a.txt"})
    assert r.status_code == 400


def _fake_github(pulls_made):
    def handler(method, path, headers, body):
        u = urlparse(path)
        q = parse_qs(u.query)
        if u.path == "/user":
            return 200, {"login": "ann"}, "application/json"
        if u.path == "/user/repos":
            return 200, [{"full_name": "acme/app", "name": "app", "owner": {"login": "acme"}, "private": True,
                          "permissions": {"push": True}, "default_branch": "main"}], "application/json"
        if u.path == "/repos/acme/app/pulls" and method == "POST":
            data = json.loads(body)
            pulls_made.append(data)
            return 201, {"number": 12, "html_url": "https://github.com/acme/app/pull/12", "title": data["title"],
                         "state": "open", "draft": False}, "application/json"
        if u.path == "/repos/acme/app/pulls":
            if pulls_made and q.get("head") == ["acme:feat/x"]:
                return 200, [{"number": 12, "html_url": "u", "title": "t", "draft": False,
                              "base": {"ref": "main"}}], "application/json"
            return 200, [], "application/json"
        if u.path.startswith("/repos/acme/app/commits/") and u.path.endswith("/check-runs"):
            return 200, {"check_runs": [{"conclusion": "success"}, {"conclusion": None}]}, "application/json"
        if u.path.startswith("/repos/acme/app/commits/") and u.path.endswith("/status"):      # a CI that posts statuses
            return 200, {"statuses": [{"context": "ci/build", "state": "failure"}]}, "application/json"
        return 404, {"message": "Not Found"}, "application/json"
    return _Server(handler)


def test_api_commit_push_and_pull_request(client, worked, tmp_path, monkeypatch):
    sid, folder = worked
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    _git(folder, "remote", "add", "origin", "https://github.com/acme/app.git")
    _git(folder, "config", "remote.origin.pushurl", str(bare))
    _git(folder, "push", "-q", "origin", "main")
    _git(folder, "update-ref", "refs/remotes/origin/main", "main")
    assert client.post("/api/code/branch", json={"repo": str(folder), "name": "feat/x"}).json()["branch"] == "feat/x"
    assert client.get("/api/code/status", params={"repo": str(folder)}).json()["dirty"] == 2
    out = client.post("/api/code/commit", json={"repo": str(folder), "message": "Add a and b", "push": True}).json()
    assert out["pushed"] and out["upstream"] == "origin/feat/x"
    made: list = []
    srv = _fake_github(made)
    monkeypatch.setenv("MAXXING_GITHUB_API", srv.url)
    try:
        vault.put("GITHUB_TOKEN", "ghp_" + "A" * 36)
        gitview.clear_cache()
        pr = client.post("/api/code/pr", json={"repo": str(folder)}).json()
        assert pr["number"] == 12 and made[0]["head"] == "feat/x" and made[0]["base"] == "main"
        assert made[0]["title"] == "Add a and b"
        st = client.get("/api/code/status", params={"repo": str(folder)}).json()
        assert st["dirty"] == 0 and st["pr"]["number"] == 12 and st["checks"] == {"total": 3, "ok": 1, "failed": 1, "pending": 1}
    finally:
        srv.close()


def test_a_pull_request_from_the_base_branch_pushes_nothing(client, worked, tmp_path):
    # "Commit, push and PR" on main pushed main to origin, then refused the pull request (same branch).
    sid, folder = worked
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    _git(folder, "remote", "add", "origin", "https://github.com/acme/app.git")
    _git(folder, "config", "remote.origin.pushurl", str(bare))
    out = client.post("/api/code/pr", json={"repo": str(folder)})
    assert out.status_code == 400 and out.json()["error"] == "same_branch"
    assert not _git(bare, "for-each-ref")


def test_api_commit_message_needs_a_change(client, worked):
    _, folder = worked
    _git(folder, "add", ".")
    _git(folder, "commit", "-qm", "all")
    r = client.post("/api/code/message", json={"repo": str(folder)})
    assert r.status_code == 400 and r.json()["error"] == "nothing"


def test_api_commit_message_is_proposed(client, worked):
    r = client.post("/api/code/message", json={"repo": str(worked[1])})
    assert r.status_code == 200 and r.json()["message"]


def test_prune_drops_photos_of_gone_sessions_and_old_ones(repo, monkeypatch):
    from maxxing import gitview
    gitview.clear_cache()
    codediff.snapshot(repo, "refs/maxxing/aaaaaaaa/1/pre")
    codediff.snapshot(repo, "refs/maxxing/bbbbbbbb/1/pre")
    assert codediff.prune(live={"aaaaaaaa"}) == 1
    refs = _git(repo, "for-each-ref", "--format=%(refname)", "refs/maxxing")
    assert "aaaaaaaa" in refs and "bbbbbbbb" not in refs
    monkeypatch.setattr(codediff.time, "time", lambda: 4_000_000_000)
    assert codediff.prune(live={"aaaaaaaa"}) == 1


def test_commit_of_chosen_files_leaves_the_other_staged_files(repo):
    (repo / "a.txt").write_text("changed\n")
    (repo / "keep.txt").write_text("also changed\n")
    _git(repo, "add", "keep.txt")
    codediff.commit(repo, "Only a", ["a.txt"])
    assert _git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["a.txt"]
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["keep.txt"]


def test_the_diff_for_a_commit_message_stops_git_at_its_limit(repo, monkeypatch):
    big = "".join(f"line {i} of a big generated file\n" for i in range(200_000))
    (repo / "big.txt").write_text(big)
    (repo / "a.txt").write_text("one\n2\nthree\n")
    now = codediff.snapshot(repo)
    head = codediff.head_sha(repo)
    whole = len(codediff.raw_diff(repo, head, now))
    real = codediff._git
    monkeypatch.setattr(codediff, "_git", lambda r, *a, **k: (_ for _ in ()).throw(AssertionError("read whole"))
                        if a and a[0] == "diff" else real(r, *a, **k))
    d = codediff.raw_diff(repo, head, now, 40_000)
    assert whole > 1_000_000 and len(d) == 40_000
    assert "big.txt" in d.split("\n\n", 1)[0] and "a.txt" in d.split("\n\n", 1)[0]     # the stat comes first


def test_a_huge_file_diff_stops_git_even_when_everything_is_asked(repo, monkeypatch):
    (repo / "big.txt").write_text("".join(f"line {i}\n" for i in range(300_000)))
    now, head = codediff.snapshot(repo), codediff.head_sha(repo)
    real = codediff._git
    monkeypatch.setattr(codediff, "_git", lambda r, *a, **k: (_ for _ in ()).throw(AssertionError("read whole"))
                        if a and a[0] == "diff" else real(r, *a, **k))
    d = codediff.diff(repo, head, now, "big.txt")
    assert d["cut"] and d["lines"] == codediff.MAX_DIFF_LINES
    monkeypatch.setattr(codediff, "MAX_FULL_LINES", 50_000)
    d = codediff.diff(repo, head, now, "big.txt", full=True)
    assert d["cut"] and 40_000 < d["lines"] <= 50_000
    small = codediff.diff(repo, head, codediff.snapshot(repo), "a.txt", full=True)
    assert not small["cut"]


def test_views_opened_together_photograph_the_tree_once(repo, monkeypatch):
    (repo / "a.txt").write_text("one\nTWO\nthree\n")
    calls = []
    real = codediff._run
    monkeypatch.setattr(codediff, "_run", lambda r, *a, **k: calls.append(a[0]) or real(r, *a, **k))
    v1 = codediff.view(repo, "uncommitted")
    v2 = codediff.view(repo, "uncommitted")
    assert v1["files"] == v2["files"] and calls.count("add") == 1 and calls.count("diff") == 2, calls
    _git(repo, "add", "a.txt")                        # the index changed: a new photo
    (repo / "keep.txt").write_text("changed\n")
    codediff.view(repo, "uncommitted")
    assert calls.count("add") == 2
    monkeypatch.setattr(codediff, "SNAP_TTL", 0)      # and once it is old
    (repo / "new.txt").write_text("n\n")
    assert "new.txt" in [f["path"] for f in codediff.view(repo, "uncommitted")["files"]]


def test_a_pull_request_number_must_be_a_real_number():
    from pydantic import ValidationError
    from maxxing.api.code import FixChecksIn, PrSessionIn
    for model in (FixChecksIn, PrSessionIn):
        assert model(repo="github:a/b", number=7).number == 7
        for bad in (True, 0, "7"):
            with pytest.raises(ValidationError):
                model(repo="github:a/b", number=bad)


def test_show_all_still_caps_a_minified_line(repo):
    (repo / "min.js").write_text("v" * 300_000)
    d = codediff.diff(repo, codediff.head_sha(repo), codediff.snapshot(repo), "min.js", full=True)
    assert not d["cut"] and d["lines"] == 1
    assert len(d["hunks"][0]["lines"][0]["s"]) <= codediff.MAX_LINE_CHARS + 2


def test_a_silent_git_is_killed_after_its_timeout(repo):
    """git blocked on a FIFO writes nothing: the read must not wait forever, the timeout still applies."""
    import time
    os.mkfifo(repo / ".git" / "packed-refs")
    t0 = time.monotonic()
    with pytest.raises(GitError) as e:
        codediff._git_capped(repo, "for-each-ref", chars=1000, timeout=2)
    assert e.value.code == "git_timeout"
    assert time.monotonic() - t0 < 6


def test_restoring_a_renamed_dangling_link(repo, tmp_path):
    """A link to nothing, renamed: going back removes the new name (exists() is False for it) and restores the old
    one; two restores at once keep their own undo photo."""
    (repo / "link").symlink_to(tmp_path / "gone")
    pre = codediff.snapshot(repo)
    (repo / "link").rename(repo / "link2")
    assert any(f["status"] == "R" for f in codediff.numstat(repo, pre, codediff.snapshot(repo, "refs/maxxing/t")))
    res = codediff.restore(repo, pre)
    assert os.path.islink(repo / "link") and not os.path.lexists(repo / "link2")
    assert codediff.restore(repo, pre)["undo"] != res["undo"]


def test_push_falls_back_on_a_github_token_only_when_credentials_are_refused(repo, monkeypatch):
    calls = []

    def fake_git(r, *args, env=None, **kw):
        calls.append(env)
        if len(calls) == 1:
            raise codediff.GitError(400, "git_failed", "fatal: could not read Username for 'https://github.com'")
        return ""
    monkeypatch.setattr(codediff, "repo_head", lambda r, counts=True: {"branch": "main", "upstream": "origin/main"})
    monkeypatch.setattr(codediff, "_git", fake_git)
    monkeypatch.setattr(codediff, "_push_tokens", lambda r: ["tok-a"])
    codediff.push(repo)
    assert calls[0] is None and calls[1]["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
    assert "tok-a" not in calls[1]["GIT_CONFIG_VALUE_0"]          # base64 in the header, never the bare token

    calls.clear()

    def refused(r, *args, env=None, **kw):
        calls.append(env)
        raise codediff.GitError(400, "git_failed", "! [rejected] main -> main (non-fast-forward)")
    monkeypatch.setattr(codediff, "_git", refused)
    with pytest.raises(codediff.GitError):
        codediff.push(repo)
    assert len(calls) == 1                                         # a refusal that is not about credentials: no retry
def test_revert_skips_a_repository_deleted_since_and_keeps_the_undo(repo, monkeypatch):
    # A later turn's repository was deleted: the first one was put back, then a 404 lost its undo.
    import shutil

    from maxxing.api import code as code_api
    other = repo.parent / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    _git(other, "config", "user.name", "Ann")
    _git(other, "config", "user.email", "a@example.com")
    (other / "o.txt").write_text("o\n")
    _git(other, "add", ".")
    _git(other, "commit", "-qm", "start")
    pre_a = codediff.snapshot(repo)
    pre_b = codediff.snapshot(other)
    entries = [{"n": 1, "repos": [{"root": str(repo), "pre": pre_a}]},
               {"n": 2, "repos": [{"root": str(other), "pre": pre_b}]}]
    monkeypatch.setattr(code_api, "_idle", lambda *a, **k: {})
    monkeypatch.setattr(code_api, "_turn_entries", lambda sid: entries)
    shutil.rmtree(other)
    (repo / "a.txt").write_text("user work not committed\n")
    out = code_api._revert("s1", 1)
    assert (repo / "a.txt").read_text() == "one\ntwo\nthree\n"
    [r] = out["repos"]
    assert out["missing"] == [str(other)]
    codediff.restore(repo, r["undo"])
    assert (repo / "a.txt").read_text() == "user work not committed\n"


def test_revert_failing_on_second_repo_keeps_first_undo(repo, monkeypatch):
    # The second repository's photo was pruned: the first was already put back, then the error lost its undo.
    from maxxing.api import code as code_api
    other = repo.parent / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    (other / "o.txt").write_text("o\n")
    _git(other, "add", ".")
    _git(other, "-c", "user.name=Ann", "-c", "user.email=a@example.com", "commit", "-qm", "start")
    pre_a = codediff.snapshot(repo)
    entries = [{"n": 1, "repos": [{"root": str(repo), "pre": pre_a}, {"root": str(other), "pre": "0" * 40}]}]
    monkeypatch.setattr(code_api, "_idle", lambda *a, **k: {})
    monkeypatch.setattr(code_api, "_turn_entries", lambda sid: entries)
    (repo / "a.txt").write_text("user work not committed\n")
    out = code_api._revert("s1", 1)
    assert (repo / "a.txt").read_text() == "one\ntwo\nthree\n"
    [r] = out["repos"]
    assert r["root"] == str(repo) and [f["root"] for f in out["failed"]] == [str(other)]
    codediff.restore(repo, r["undo"])
    assert (repo / "a.txt").read_text() == "user work not committed\n"
    entries[0]["repos"] = entries[0]["repos"][1:]             # nothing put back anywhere: the error itself
    with pytest.raises(GitError):
        code_api._revert("s1", 1)

def test_restores_of_the_same_repository_at_once_do_not_fail_halfway(repo):
    # Two restores at once (a double click): both deleted the same files, the second hit FileNotFoundError (500)
    # with only part of the files removed and its undo lost.
    import threading

    for i in range(400):
        (repo / f"new{i}.txt").write_text("x\n")
    errors, results = [], []
    start = threading.Barrier(8)

    def run():
        start.wait()
        try:
            results.append(codediff.restore(repo, "HEAD"))
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert not any(repo.glob("new*.txt")) and len(results) == 8
    assert sum(len(r["removed"]) for r in results) == 400


def test_a_failing_restore_of_a_rename_still_answers_the_undo(repo, monkeypatch):
    # The new name was deleted, then git restore failed: nothing was in `removed`, so the error lost the undo.
    pre = codediff.snapshot(repo)
    os.rename(repo / "a.txt", repo / "b.txt")
    real = codediff._git

    def failing(r, *args, **kw):
        if args[:1] == ("restore",):
            raise GitError(504, "git_timeout", "git restore took more than 60 s")
        return real(r, *args, **kw)
    monkeypatch.setattr(codediff, "_git", failing)
    res = codediff.restore(repo, pre)
    assert res["error"] and res["undo"]
    monkeypatch.setattr(codediff, "_git", real)
    codediff.restore(repo, res["undo"])
    assert (repo / "b.txt").read_text() == "one\ntwo\nthree\n"


def test_restore_never_deletes_ignored_files_of_a_folder_that_replaced_a_file(repo):
    # keep.txt became a folder holding an ignored file: the photo lacks it, git restore deleted it for good.
    pre = codediff.snapshot(repo)
    (repo / "a.txt").write_text("changed\n")
    (repo / "keep.txt").unlink()
    (repo / "keep.txt").mkdir()
    (repo / "keep.txt" / "secret.env").write_text("s\n")
    with pytest.raises(GitError) as e:
        codediff.restore(repo, pre)
    assert e.value.code == "ignored_files"
    assert (repo / "keep.txt" / "secret.env").read_text() == "s\n" and (repo / "a.txt").read_text() == "changed\n"


def test_restore_one_file_whose_name_is_not_utf8(repo):
    # The view shows the name with U+FFFD and sends it back: as a literal pathspec it matched nothing.
    name = os.fsdecode(b"caf\xe9.txt")
    (repo / name).write_text("v1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "odd name")
    pre = codediff.snapshot(repo)
    (repo / name).write_text("v2\n")
    (repo / "a.txt").write_text("changed\n")
    res = codediff.restore(repo, pre, ["caf�.txt"])
    assert (repo / name).read_text() == "v1\n" and res["restored"] == ["caf�.txt"]
    assert (repo / "a.txt").read_text() == "changed\n"
    codediff.restore(repo, res["undo"], res["restored"])
    assert (repo / name).read_text() == "v2\n"


def test_api_undo_skips_a_repository_gone_after_putting_back_the_others(client, worked):
    # The first repository was put back, then the missing one raised a 404: the client was told it failed.
    sid, folder = worked
    r = client.get(f"/api/sessions/{sid}/changes").json()["repos"][0]
    res = client.post("/api/code/restore", json={"repo": r["root"], "source": r["pre"], "paths": ["b.txt"]}).json()
    gone = r["root"] + "/gone"
    out = client.post("/api/code/undo", json={"repos": [{"root": r["root"], "undo": res["undo"]},
                                                        {"root": gone, "undo": res["undo"]}]})
    assert out.status_code == 200 and (folder / "b.txt").exists()
    assert [x["root"] for x in out.json()["repos"]] == [r["root"]] and out.json()["missing"] == [gone]


def test_api_undo_refuses_more_repositories_than_it_puts_back(client, worked):
    # Past 20 repositories the oldest were silently skipped: "Restore" left them undone.
    sid, folder = worked
    r = client.get(f"/api/sessions/{sid}/changes").json()["repos"][0]
    res = client.post("/api/code/restore", json={"repo": r["root"], "source": r["pre"], "paths": ["b.txt"]}).json()
    many = [{"root": r["root"] + f"/gone{i}", "undo": res["undo"]} for i in range(20)]
    out = client.post("/api/code/undo", json={"repos": many + [{"root": r["root"], "undo": res["undo"]}]})
    assert out.status_code == 400 and out.json()["error"] == "too_many"
    assert not (folder / "b.txt").exists()


def test_api_undo_refuses_paths_that_are_not_a_list(client, worked):
    # A string was read letter by letter ("." = the whole repository), a number gave a 500.
    sid, folder = worked
    r = client.get(f"/api/sessions/{sid}/changes", params={"n": 1}).json()["repos"][0]
    res = client.post("/api/code/restore", json={"repo": r["root"], "source": r["pre"]}).json()
    assert not (folder / "a.txt").exists() and not (folder / "b.txt").exists()
    for paths in ("a.txt", 5):
        out = client.post("/api/code/undo", json={"repos": [{"root": r["root"], "undo": res["undo"], "paths": paths}]})
        assert out.status_code == 422
    assert not (folder / "a.txt").exists() and not (folder / "b.txt").exists()


def test_the_photo_index_is_kept_between_photos(repo):
    """The next photo starts from the last photo's index: untracked files that did not change are not hashed again."""
    (repo / "notes.txt").write_text("untracked\n")
    codediff.snapshot(repo, "refs/maxxing/t/1/pre")
    kept = repo / ".git" / codediff.PHOTO_INDEX
    assert kept.is_file()
    listed = subprocess.run(["git", "-C", str(repo), "ls-files"], capture_output=True, text=True, check=True,
                            env={**ENV, "HOME": str(repo), "GIT_INDEX_FILE": str(kept)}).stdout.split()
    assert "notes.txt" in listed
    assert "notes.txt" not in _git(repo, "ls-files").split()          # never the user's own index
    (repo / "notes.txt").unlink()                                       # still exact after changes and a commit
    (repo / "a.txt").write_text("x\n")
    _git(repo, "commit", "-qam", "next")
    (repo / "b.txt").write_text("b\n")
    sha = codediff.snapshot(repo, "refs/maxxing/t/2/pre")
    assert _git(repo, "ls-tree", "-r", "--name-only", sha).split() == [".gitignore", "a.txt", "b.txt", "keep.txt"]
    assert not [p for p in (repo / ".git").iterdir() if p.name.startswith(codediff.PHOTO_INDEX + ".")]


def test_a_big_untracked_file_is_never_copied_into_git(repo, monkeypatch):
    monkeypatch.setattr(codediff, "MAX_PHOTO_BYTES", 1000)
    (repo / "small.txt").write_text("s\n")
    (repo / "dump.sql").write_text("y" * 500)                           # small at first: photographed
    first = codediff.snapshot(repo, "refs/maxxing/t/1/pre")
    assert "dump.sql" in _git(repo, "ls-tree", "-r", "--name-only", first)
    for n in range(2, 5):                                              # then rewritten big before each turn
        (repo / "dump.sql").write_text(str(n) * 5000)
        sha = codediff.snapshot(repo, f"refs/maxxing/t/{n}/pre")
        names = _git(repo, "ls-tree", "-r", "--name-only", sha).split()
        assert "dump.sql" not in names and "small.txt" in names
        blob = _git(repo, "hash-object", "dump.sql").strip()
        assert subprocess.run(["git", "-C", str(repo), "cat-file", "-e", blob], capture_output=True).returncode != 0


def test_a_file_ignored_after_a_photo_leaves_the_next_photos(repo):
    """A file photographed while untracked, then ignored by the owner, is not kept by the photo index."""
    (repo / "token.env").write_text("TOKEN=x\n")
    codediff.snapshot(repo, "refs/maxxing/t/1/pre")
    (repo / ".gitignore").write_text("secret.env\ntoken.env\n")
    (repo / "token.env").write_text("TOKEN=new-secret\n")
    sha = codediff.snapshot(repo, "refs/maxxing/t/2/pre")
    assert "token.env" not in _git(repo, "ls-tree", "-r", "--name-only", sha).split()
    blob = _git(repo, "hash-object", "token.env").strip()
    assert subprocess.run(["git", "-C", str(repo), "cat-file", "-e", blob], capture_output=True).returncode != 0


def test_an_ignored_file_that_grows_big_is_never_copied_into_git(repo, monkeypatch):
    monkeypatch.setattr(codediff, "MAX_PHOTO_BYTES", 1000)
    (repo / "dump.sql").write_text("y" * 500)
    codediff.snapshot(repo, "refs/maxxing/t/1/pre")
    (repo / ".gitignore").write_text("secret.env\ndump.sql\n")
    (repo / "dump.sql").write_text("z" * 5000)
    sha = codediff.snapshot(repo, "refs/maxxing/t/2/pre")
    assert "dump.sql" not in _git(repo, "ls-tree", "-r", "--name-only", sha).split()
    blob = _git(repo, "hash-object", "dump.sql").strip()
    assert subprocess.run(["git", "-C", str(repo), "cat-file", "-e", blob], capture_output=True).returncode != 0


def test_an_ignored_file_tracked_by_the_real_index_stays_in_the_photos(repo):
    (repo / ".gitignore").write_text("secret.env\nkeep.txt\n")           # tracked, then matched by .gitignore
    (repo / "keep.txt").write_text("changed\n")
    codediff.snapshot(repo, "refs/maxxing/t/1/pre")
    sha = codediff.snapshot(repo, "refs/maxxing/t/2/pre")
    assert _git(repo, "show", f"{sha}:keep.txt") == "changed\n"


def test_a_refused_path_leaves_no_undo_photo(repo):
    sha = codediff.snapshot(repo, "refs/maxxing/t/1/pre")
    with pytest.raises(GitError) as e:
        codediff.restore(repo, sha, ["../x"])
    assert e.value.status == 400
    assert not _git(repo, "for-each-ref", "refs/maxxing/undo/").strip()


def test_a_tab_in_a_file_name_keeps_its_line_counts(repo):
    a = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "x\ty.txt").write_text("1\n2\n3\n")             # git's numstat -z prints "3\t0\tx\ty.txt"
    (repo / "a.txt").write_text("one\nthree\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "tab")
    b = _git(repo, "rev-parse", "HEAD").strip()
    files = {f["path"]: f for f in codediff.numstat(repo, a, b)}
    assert (files["x\ty.txt"]["add"], files["x\ty.txt"]["del"]) == (3, 0)
    assert (files["a.txt"]["add"], files["a.txt"]["del"]) == (0, 1)
