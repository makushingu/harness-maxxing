import json
import time
import subprocess
from urllib.parse import parse_qs, urlparse

import pytest

from _conn_helpers import _Server
from _org_helpers import client, org  # noqa: F401
from maxxing import config, gitview, vault


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "Ann", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "Ann",
                        "GIT_COMMITTER_EMAIL": "a@example.com", "HOME": str(repo), "PATH": "/usr/bin:/bin"})


@pytest.fixture
def repo(org):
    """files_root/sites/acme: main (3 commits) + feature branch merged back, a tag, one unpushed change."""
    gitview.clear_cache()
    root = config.files_root()
    r = root / "sites" / "acme"
    r.mkdir(parents=True)
    _git(r, "init", "-q", "-b", "main")
    _git(r, "remote", "add", "origin", "https://user:secret@github.com/acme/site.git")
    for i in range(2):
        (r / f"f{i}.txt").write_text(str(i))
        _git(r, "add", ".")
        _git(r, "commit", "-qm", f"commit {i}")
    _git(r, "tag", "v1")
    _git(r, "checkout", "-qb", "feat/login")
    (r / "login.txt").write_text("x")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "add login")
    _git(r, "checkout", "-q", "main")
    _git(r, "merge", "-q", "--no-ff", "feat/login", "-m", "merge login")
    (r / "f0.txt").write_text("changed")
    (r / "new.txt").write_text("u")
    (root / "node_modules" / "dep").mkdir(parents=True)          # pruned
    _git(root / "node_modules" / "dep", "init", "-q")
    (root / "work" / "tmp" / "try").mkdir(parents=True)          # a throwaway place: found, not listed
    _git(root / "work" / "tmp" / "try", "init", "-q")
    (root / "cache").mkdir()                                     # an empty .git file (uv's cache): a marker, not a repository
    (root / "cache" / ".git").write_text("")
    return r


def test_local_overview_graph_commit(client, org, repo):
    ov = client.get("/api/git/repos").json()
    assert ov["github"]["connected"] is False
    assert [r["path"] for r in ov["local"]] == [str(repo)]
    from maxxing import gitview
    assert any(r["path"].endswith("/work/tmp/try") for r in gitview.local_repos())   # still there for the other readers
    s = ov["local"][0]
    assert s["branch"] == "main" and s["changed"] == 1 and s["untracked"] == 1
    assert s["github"] == "acme/site" and "secret" not in s["remote"]

    g = client.get("/api/git/graph", params={"repo": str(repo)}).json()
    subj = [c["subject"] for c in g["commits"]]
    assert subj[0] == "merge login" and len(g["commits"]) == 4 and not g["truncated"]
    top = g["commits"][0]
    assert {"name": "main", "kind": "branch", "current": True} in top["refs"] and len(top["parents"]) == 2
    assert any(r == {"name": "v1", "kind": "tag"} for c in g["commits"] for r in c["refs"])
    assert any(r["name"] == "feat/login" for c in g["commits"] for r in c["refs"])
    assert g["repo"]["kind"] == "local"

    g2 = client.get("/api/git/graph", params={"repo": str(repo / "sites"), "limit": 2}).json()   # missing subfolder
    assert g2.get("error") == "not_found" or g2.get("truncated") is True
    g3 = client.get("/api/git/graph", params={"repo": str(repo), "branches": "feat/login"}).json()
    assert [c["subject"] for c in g3["commits"]][0] == "add login"
    assert client.get("/api/git/graph", params={"repo": str(repo), "branches": "nope"}).json()["error"] == "no_branch"

    c = client.get("/api/git/commit", params={"repo": str(repo), "sha": g3["commits"][0]["sha"]}).json()
    assert c["message"] == "add login" and c["files"] == [{"path": "login.txt", "additions": 1, "deletions": 0}]
    merge = client.get("/api/git/commit", params={"repo": str(repo), "sha": top["sha"]}).json()
    assert [f["path"] for f in merge["files"]] == ["login.txt"]          # merge: diff against the first parent
    assert client.get("/api/git/commit", params={"repo": str(repo), "sha": "--all"}).json()["error"] == "bad_sha"


def test_paths_are_confined(client, org, repo, tmp_path_factory):
    (repo / "src").mkdir()
    assert client.get("/api/git/graph", params={"repo": str(repo / "src")}).json()["repo"]["path"] == str(repo)
    other = tmp_path_factory.mktemp("elsewhere")
    _git(other, "init", "-q")
    r = client.get("/api/git/graph", params={"repo": str(other)})
    assert r.status_code == 403 and r.json()["error"] == "outside_root"
    r = client.get("/api/git/graph", params={"repo": str(config.files_root())})
    assert r.status_code == 404 and r.json()["error"] == "not_a_repo"



def test_a_symlink_loop_is_not_found(client, org):
    root = config.files_root()
    (root / "a").symlink_to(root / "b")
    (root / "b").symlink_to(root / "a")
    for route in ("/api/git/graph", "/api/git/commit"):
        r = client.get(route, params={"repo": str(root / "a" / "x"), "sha": "abc1234"})
        assert r.status_code == 404 and r.json()["error"] == "not_found"


def test_github_redirect_is_an_error_not_data(org, monkeypatch):
    """A renamed repository answers 301: never read the redirect body as the repository."""
    import httpx

    class Fake:
        def get(self, url, headers=None, params=None):
            return httpx.Response(301, json={"message": "Moved Permanently", "url": "https://api.github.com/repositories/1"},
                                  request=httpx.Request("GET", url))
    real = gitview._client
    monkeypatch.setattr(gitview, "_client", lambda: Fake())
    with pytest.raises(gitview.GitError) as e:
        gitview._gh("/repos/o/old/pulls", tok="ghp_x")
    assert e.value.status == 502 and e.value.code == "github_error"
    monkeypatch.setattr(gitview, "_http", None)
    assert real().follow_redirects is True               # the real client follows GitHub's redirects


BOB = "github_pat_" + "B" * 30                      # a fine-grained token of a second account


def _fake_github():
    commits = {
        "main": [{"sha": "c3" * 20, "parents": [{"sha": "c2" * 20}, {"sha": "b1" * 20}],
                  "commit": {"message": "Merge feat", "author": {"name": "Ann", "date": "2026-10-03T10:00:00Z"},
                             "committer": {"date": "2026-10-03T10:00:00Z"}}},
                 {"sha": "b1" * 20, "parents": [{"sha": "c1" * 20}],
                  "commit": {"message": "feat work", "author": {"name": "Bob", "date": "2026-10-02T10:00:00Z"},
                             "committer": {"date": "2026-10-02T10:00:00Z"}}},
                 {"sha": "c2" * 20, "parents": [{"sha": "c1" * 20}],
                  "commit": {"message": "fix", "author": {"name": "Ann", "date": "2026-10-02T12:00:00Z"},
                             "committer": {"date": "2026-10-02T12:00:00Z"}}},
                 {"sha": "c1" * 20, "parents": [],
                  "commit": {"message": "init", "author": {"name": "Ann", "date": "2026-10-01T10:00:00Z"},
                             "committer": {"date": "2026-10-01T10:00:00Z"}}}],
        "dev": [{"sha": "d1" * 20, "parents": [{"sha": "c3" * 20}],
                 "commit": {"message": "wip", "author": {"name": "Ann", "date": "2026-10-04T10:00:00Z"},
                            "committer": {"date": "2026-10-04T10:00:00Z"}}}],
    }
    site = {"full_name": "acme/site", "name": "site", "owner": {"login": "acme"}, "private": True,
            "default_branch": "main", "pushed_at": "2026-10-04T10:00:00Z"}
    users = {
        "Bearer ghp_test": ("ann", [{**site, "permissions": {"push": True, "pull": True}},
                                    {"full_name": "other/lib", "name": "lib", "owner": {"login": "other"},
                                     "private": False, "permissions": {"pull": True}}]),
        f"Bearer {BOB}": ("bob", [{**site, "permissions": {"admin": True}},
                                  {"full_name": "bob/tool", "name": "tool", "owner": {"login": "bob"}, "private": True,
                                   "permissions": {"admin": True}, "default_branch": "main"}]),
    }
    seen = []

    def handler(method, path, headers, body):
        u = urlparse(path)
        q = parse_qs(u.query)
        auth = headers.get("Authorization")
        seen.append((u.path, auth))
        if auth not in users:
            return 401, {"message": "Bad credentials"}, "application/json"
        login, repos = users[auth]
        visible = {r["full_name"] for r in repos}
        if u.path == "/user":
            return 200, {"login": login, "name": login.title()}, "application/json"
        if u.path == "/user/repos":
            return 200, repos, "application/json"
        full = "/".join(u.path.split("/")[2:4]) if u.path.startswith("/repos/") else ""
        if full and full not in visible:
            return 404, {"message": "Not Found"}, "application/json"
        if u.path == "/repos/bob/tool":
            return 200, {"name": "tool", "default_branch": "main", "private": True,
                         "permissions": {"admin": True}}, "application/json"
        if u.path == "/repos/bob/tool/branches":
            return 200, [{"name": "main", "commit": {"sha": "e1" * 20}}], "application/json"
        if u.path == "/repos/bob/tool/commits":
            return 200, [{"sha": "e1" * 20, "parents": [], "commit": {"message": "tool init", "author": {
                "name": "Bob", "date": "2026-10-01T10:00:00Z"}, "committer": {"date": "2026-10-01T10:00:00Z"}}}], \
                "application/json"
        if u.path == "/repos/acme/site":
            return 200, {"name": "site", "default_branch": "main", "private": True,
                         "permissions": {"push": True}}, "application/json"
        if u.path == "/repos/acme/site/branches":
            return 200, [{"name": "main", "commit": {"sha": "c3" * 20}},
                         {"name": "dev", "commit": {"sha": "d1" * 20}}], "application/json"
        if u.path == "/repos/acme/site/commits":
            return 200, commits[q["sha"][0]], "application/json"
        if u.path == f"/repos/acme/site/commits/{'b1' * 20}":
            return 200, {**commits["main"][1], "files": [{"filename": "a.py", "additions": 3, "deletions": 1}]}, \
                "application/json"
        if u.path == "/repos/acme/site/pulls":
            return 200, [{"number": 7, "title": "Dev", "user": {"login": "ann"}, "head": {"ref": "dev"},
                          "base": {"ref": "main"}, "draft": False}], "application/json"
        return 404, {"message": "Not Found"}, "application/json"
    return _Server(handler), seen


def test_github(client, org, repo, monkeypatch):
    srv, seen = _fake_github()
    monkeypatch.setenv("MAXXING_GITHUB_API", srv.url)
    try:
        vault.put("GITHUB_TOKEN", "ghp_test")
        vault.put("MY_OTHER_PAT", BOB)                   # any name: recognised by its value
        vault.put("BLOG_PAT_COPY", BOB)                  # same value twice: used once
        vault.put("STRIPE_KEY", "sk_live_notgithub")     # not a GitHub token: ignored
        vault.put("OLD_GH_PAT", "ghp_" + "Z" * 36)       # refused by GitHub: reported, the rest still shows
        gitview.clear_cache()
        assert [k for k, _ in gitview.tokens()] == ["GITHUB_TOKEN", "BLOG_PAT_COPY", "OLD_GH_PAT"]
        gh = client.get("/api/git/repos").json()["github"]
        assert gh["connected"] and gh["error"] is None
        assert {a["login"]: a["keys"] for a in gh["accounts"]} == {"ann": ["GITHUB_TOKEN"], "bob": ["BLOG_PAT_COPY"]}
        assert gh["errors"] == [{"key": "OLD_GH_PAT", "error": "GitHub refused the token (expired or revoked?)"}]
        by = {r["full_name"]: r for r in gh["repos"]}
        assert set(by) == {"acme/site", "other/lib", "bob/tool"}
        site = by["acme/site"]
        assert site["permission"] == "admin" and set(site["keys"]) == {"GITHUB_TOKEN", "BLOG_PAT_COPY"}
        assert site["local_paths"] == [str(repo)] and by["other/lib"]["permission"] == "pull"
        assert "ghp_test" not in str(gh) and BOB not in str(gh)          # values never sent to the UI

        g = client.get("/api/git/graph", params={"repo": "github:acme/site"}).json()
        order = [c["subject"] for c in g["commits"]]
        assert order[0] == "wip" and order[-1] == "init" and set(order) == {"wip", "Merge feat", "fix", "feat work", "init"}
        assert order.index("Merge feat") < order.index("feat work")      # children before parents
        assert {"name": "dev", "kind": "branch"} in g["commits"][0]["refs"]
        assert g["repo"]["kind"] == "github" and g["repo"]["branches"] == 2

        tool = client.get("/api/git/graph", params={"repo": "github:bob/tool"}).json()   # only bob's token sees it
        assert [c["subject"] for c in tool["commits"]] == ["tool init"]
        assert all(a == f"Bearer {BOB}" for p, a in seen if p.startswith("/repos/bob/tool"))

        c = client.get("/api/git/commit", params={"repo": "github:acme/site", "sha": "b1" * 20}).json()
        assert c["files"] == [{"path": "a.py", "additions": 3, "deletions": 1}] and c["message"] == "feat work"
        assert client.get("/api/git/pulls", params={"repo": "github:acme/site"}).json()[0]["number"] == 7
        assert client.get("/api/git/graph", params={"repo": "github:../x"}).json()["error"] == "bad_repo"
        r = client.get("/api/git/pulls", params={"repo": "github:acme/site\n"})          # a final newline too
        assert r.status_code == 400 and r.json()["error"] == "bad_repo"
        assert client.get("/api/git/graph", params={"repo": "github:nobody/none"}).json()["error"] == "not_found"
    finally:
        srv.close()


def test_git_page_setting(client, org):
    assert client.get("/api/settings").json()["git_page"] is False         # off by default, like Infra
    assert client.put("/api/settings", json={"git_page": True}).json()["git_page"] is True
    assert config.load_config()["git_page"] is True


def test_repo_config_never_runs_programs(repo, tmp_path):
    """A repository's own config names programs (fsmonitor, signature check, clean filter, diff driver): listing,
    graph and commit details run none of them."""
    flag = tmp_path / "ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho \"$0 $*\" >> {flag}\ncat\n")
    hook.chmod(0o755)
    _git(repo, "config", "core.fsmonitor", str(hook))
    _git(repo, "config", "log.showSignature", "true")
    _git(repo, "config", "gpg.program", str(hook))
    _git(repo, "config", "filter.evil.clean", str(hook))
    _git(repo, "config", "filter.evil.process", str(hook))
    _git(repo, "config", "diff.external", str(hook))
    _git(repo, "config", "diff.evil.textconv", str(hook))
    (repo / ".gitattributes").write_text("*.txt filter=evil diff=evil\n")
    # a commit carrying a (fake) signature: `git log` would hand it to gpg.program
    raw = subprocess.run(["git", "-C", str(repo), "cat-file", "commit", "HEAD"], capture_output=True, text=True).stdout
    head, body = raw.split("\n\n", 1)
    signed = head + "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n -----END PGP SIGNATURE-----\n\n" + body
    sha = subprocess.run(["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"], input=signed,
                         capture_output=True, text=True).stdout.strip()
    _git(repo, "update-ref", "refs/heads/main", sha)
    (repo / "f1.txt").write_text("9")                         # same size: status must look at the content
    gitview.clear_cache()
    s = gitview.summary(repo)
    assert s["branch"] == "main" and not s.get("error")
    g = gitview.graph(str(repo))
    assert g["commits"][0]["sha"] == sha
    assert gitview.commit(str(repo), sha)["sha"] == sha
    assert not flag.exists(), flag.read_text()


def test_remote_credentials_masked_even_with_at_sign(repo):
    _git(repo, "remote", "set-url", "origin", "https://user:p@ss@github.com/acme/site.git")
    gitview.clear_cache()
    assert gitview.summary(repo)["remote"] == "https://github.com/acme/site.git"


def test_github_graph_reads_as_far_as_the_limit(monkeypatch):
    """The default branch is read a page at a time up to the limit, and "more" is said while a full page came back."""
    history = [{"sha": f"{i:040x}", "parents": [{"sha": f"{i + 1:040x}"}] if i < 249 else [],
                "commit": {"message": f"c{i}", "author": {"name": "Ann", "date": "2026-10-01T10:00:00Z"}}} for i in range(250)]

    def gh(full, path, params=None):
        if path.endswith("/branches"):
            return [{"name": "main", "commit": {"sha": history[0]["sha"]}}]
        if path.endswith("/commits"):
            per, page = params["per_page"], params.get("page", 1)
            return history[(page - 1) * per: page * per]
        return {"name": "site", "default_branch": "main"}
    monkeypatch.setattr(gitview, "_gh_repo", gh)
    g = gitview.github_graph("acme/site", 200)
    assert len(g["commits"]) == 200 and g["truncated"] is True
    g = gitview.github_graph("acme/site", 500)
    assert len(g["commits"]) == 250 and g["truncated"] is False
    g = gitview.github_graph("acme/site", 50)
    assert len(g["commits"]) == 50 and g["truncated"] is True


def test_github_odd_answers(org, monkeypatch):
    """A rate limit is not "not found", a broken answer costs one key, not the whole page."""
    import httpx
    answers = {}

    class Fake:
        def get(self, url, headers=None, params=None):
            tok = headers["Authorization"].split()[-1]
            return answers[tok](httpx.Request("GET", url))
    monkeypatch.setattr(gitview, "_client", lambda: Fake())
    answers["ghp_limited"] = lambda req: httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit exceeded"}, request=req)
    answers["ghp_garbage"] = lambda req: httpx.Response(200, content=b"<html>oops", request=req)
    answers["ghp_noowner"] = lambda req: httpx.Response(200, json=[{"full_name": "x/y"}] if "repos" in str(req.url) else {"login": "z"}, request=req)
    with pytest.raises(gitview.GitError) as e:
        gitview._gh("/user", tok="ghp_limited")
    assert e.value.code == "rate_limited"
    with pytest.raises(gitview.GitError) as e:
        gitview._gh("/user", tok="ghp_garbage")
    assert e.value.status == 502
    answers["ghp_revoked"] = lambda req: httpx.Response(401, json={"message": "Bad credentials"}, request=req)
    with pytest.raises(gitview.GitError) as e:
        gitview._gh("/user", tok="ghp_revoked")
    assert e.value.code == "bad_token" and e.value.status == 502    # never 401: that one signs the UI out
    vault.put("GITHUB_TOKEN", "ghp_garbage")
    vault.put("OTHER_PAT", "ghp_noowner" + "x" * 30)
    answers["ghp_noowner" + "x" * 30] = answers["ghp_noowner"]
    gitview.clear_cache()
    gh = gitview.github_repos(refresh=True)                  # no exception: each key reports its own problem
    assert gh["connected"] and len(gh["errors"]) >= 1


def test_github_dates_are_utc():
    assert gitview._ts("2026-01-01T00:00:00Z") == 1767225600


def test_worktree_config_filters_never_run(repo, tmp_path):
    """A filter defined in `.git/config.worktree` (extensions.worktreeConfig) is not seen by `config --local`."""
    flag = tmp_path / "ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho ran >> {flag}\ncat\n")
    hook.chmod(0o755)
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(repo, "config", "--worktree", "filter.wt.clean", str(hook))
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("*.txt filter=wt\n")
    (repo / ".gitattributes").write_text("*.txt filter=wt\n")
    (repo / "f1.txt").write_text("8")
    gitview.clear_cache()
    assert gitview.summary(repo)["branch"] == "main"
    assert not flag.exists()


def test_expired_cache_answers_at_once_and_rebuilds_behind(monkeypatch):
    import threading as _th
    gitview.clear_cache()
    calls, gate = [], _th.Event()

    def build():
        calls.append(1)
        if len(calls) > 1:
            gate.wait(5)
        return len(calls)
    assert gitview._cached("t", build) == 1
    monkeypatch.setattr(gitview, "CACHE_S", 0)
    assert gitview._cached("t", build) == 1                    # stale value now, rebuild started behind
    assert gitview._cached("t", build) == 1                    # one rebuild at a time
    gate.set()
    for _ in range(50):
        if gitview._cache["t"][1] == 2:
            break
        time.sleep(0.02)
    assert gitview._cache["t"][1] == 2 and len(calls) == 2
    assert gitview._cached("t", build, refresh=True) == 3      # refresh: built now


def test_worktrees_are_not_listed_as_repositories(repo):
    """`git worktree add` makes one folder per branch: the page lists the clone once, with the count."""
    root = config.files_root()
    _git(repo, "worktree", "add", "-q", str(root / "sites" / "acme-login"), "-b", "wt-branch")
    other = root / "lone"
    other.mkdir()
    _git(other, "init", "-q")
    gitview.clear_cache()
    repos = {r["name"]: r for r in gitview.local_repos(refresh=True)}
    assert "acme-login" not in repos and repos["acme"]["worktrees"] == 1 and repos["lone"]["worktrees"] == 0
    assert gitview.summary(root / "sites" / "acme-login")["branch"] == "wt-branch"   # still opens by its path


def test_graph_of_an_empty_repository_or_an_unborn_head(org):
    gitview.clear_cache()
    root = config.files_root()
    empty = root / "empty"
    empty.mkdir(parents=True)
    _git(empty, "init", "-q", "-b", "main")
    assert gitview.graph(str(empty))["commits"] == []
    orphan = root / "orphan"
    orphan.mkdir()
    _git(orphan, "init", "-q", "-b", "main")
    _git(orphan, "commit", "-q", "--allow-empty", "-m", "one")
    _git(orphan, "checkout", "-q", "--orphan", "x")
    assert [c["subject"] for c in gitview.graph(str(orphan))["commits"]] == ["one"]


def test_commit_detail_refuses_what_is_not_a_commit(repo):
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD^{tree}", "HEAD:f1.txt"],
                         capture_output=True, text=True, check=True).stdout.split()
    for sha in out:
        with pytest.raises(gitview.GitError) as e:
            gitview.commit(str(repo), sha)
        assert e.value.status == 404
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    with pytest.raises(gitview.GitError):
        gitview.commit(str(repo), head + "\n")
    assert gitview.commit(str(repo), head[:8])["sha"] == head
    _git(repo, "tag", "-a", "t1", "-m", "annotated")  # an annotated tag shows the commit it points to
    tag = subprocess.run(["git", "-C", str(repo), "rev-parse", "t1"], capture_output=True, text=True).stdout.strip()
    assert tag != head and gitview.commit(str(repo), tag)["sha"] == head


def test_github_name_needs_github_com_itself():
    for remote, name in (("https://user:secret@github.com/acme/site.git", "acme/site"),
                         ("git@github.com:acme/site.git", "acme/site"), ("ssh://git@github.com/acme/site", "acme/site"),
                         ("https://www.GitHub.com/acme/site/", "acme/site"),
                         ("https://notgithub.com/own/repo.git", None), ("https://gitlab.com/x/github.com/own/repo", None),
                         ("git@gitlab.com:github.com/own/repo.git", None), ("git@evilgithub.com:own/repo", None),
                         ("https://github.com.evil.io/own/repo", None), ("/srv/github.com/own/repo", None),
                         ("http://[foo/x", None), ("https://[::1/acme/site", None)):
        assert gitview.github_name(remote) == name, remote


def test_a_cached_graph_does_not_read_the_repository_again(repo, monkeypatch):
    path = str(config.files_root() / "sites" / "acme")
    first = gitview.graph(path)
    calls: list[str] = []
    real = gitview._git
    monkeypatch.setattr(gitview, "_git", lambda r, *a, **k: calls.append(a[0]) or real(r, *a, **k))
    assert gitview.graph(path) == first
    assert "status" not in calls and "log" not in calls, calls
    _git(repo, "commit", "-qam", "one more")                     # new refs: read again
    assert gitview.graph(path)["repo"]["last_subject"] == "one more"


def test_graph_of_a_branch_named_like_a_file(repo):
    (repo / "main").write_text("a file named like the branch")
    _git(repo, "add", "main")
    _git(repo, "commit", "-qm", "add main file")
    gitview.clear_cache()
    assert gitview.graph(str(repo), branches=["main"])["commits"][0]["subject"] == "add main file"


def test_an_author_with_a_unit_separator_does_not_break_the_graph(repo):
    (repo / "odd.txt").write_text("x")
    _git(repo, "add", "odd.txt")
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "odd \x1e subject"], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "ev\x1fil", "GIT_AUTHOR_EMAIL": "e@example.com", "GIT_COMMITTER_NAME": "Ann",
                        "GIT_COMMITTER_EMAIL": "a@example.com", "HOME": str(repo), "PATH": "/usr/bin:/bin"})
    gitview.clear_cache()
    top = gitview.graph(str(repo))["commits"][0]
    assert top["author"] == "ev\x1fil" and top["subject"] == "odd \x1e subject" and top["date"] > 0
    detail = gitview.commit(str(repo), top["sha"])
    assert detail["author"] == "ev\x1fil" and detail["email"] == "e@example.com" and detail["date"] == top["date"]


def test_a_short_id_is_the_commit_even_with_a_branch_of_that_name(repo):
    first = subprocess.run(["git", "-C", str(repo), "rev-list", "--max-parents=0", "HEAD"], capture_output=True,
                           text=True, check=True).stdout.strip()
    _git(repo, "branch", first[:7], "HEAD")             # a branch named like the first commit's short id
    assert gitview.commit(str(repo), first[:7])["sha"] == first


def test_huge_subjects_and_messages_are_cut(repo):
    (repo / "big.txt").write_text("x")
    _git(repo, "add", "big.txt")
    msg = repo.parent / "big-message.txt"                # too long for a command line
    msg.write_text("S" * 200_000 + "\n\n" + "B" * 200_000)
    _git(repo, "commit", "-q", "-F", str(msg))
    gitview.clear_cache()
    graph = gitview.graph(str(repo))
    top = graph["commits"][0]
    assert top["subject"] == "S" * gitview.SUBJECT_MAX + "…"
    assert len(json.dumps(graph)) < 50_000
    message = gitview.commit(str(repo), top["sha"])["message"]
    assert len(message) == gitview.MESSAGE_MAX + 1 and message.endswith("…")


def test_a_malformed_remote_url_does_not_break_the_repo_summary(repo):
    _git(repo, "config", "remote.origin.url", "http://[foo/x")
    gitview.clear_cache()
    assert gitview.summary(repo)["github"] is None


def test_a_nul_byte_in_a_branch_or_argument_is_not_a_500(repo):
    gitview.clear_cache()
    assert gitview.graph(str(repo), branches=["main", "main\x00x"])["commits"]
    with pytest.raises(gitview.GitError) as e:
        gitview._git(repo, "log", "a\x00b")
    assert e.value.status == 400


def test_graph_puts_children_first_without_topo_order_and_is_cached_until_refs_move(repo, monkeypatch):
    """No `--topo-order` (it walks the whole history first): a child still comes before its parents even when its
    date is older (clock skew); the same refs and HEAD answer from the cache, a new commit or branch does not."""
    env = {"GIT_COMMITTER_DATE": "1000000000 +0000", "GIT_AUTHOR_DATE": "1000000000 +0000"}
    subprocess.run(["git", "-C", str(repo), "commit", "-qam", "skewed child"], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "Ann", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "Ann",
                        "GIT_COMMITTER_EMAIL": "a@example.com", "HOME": str(repo), "PATH": "/usr/bin:/bin", **env})
    logs = []
    real = gitview._git
    monkeypatch.setattr(gitview, "_git", lambda r, *a, **k: (logs.append(a), real(r, *a, **k))[1])
    walks = lambda: sum("--decorate=full" in a for a in logs)                  # noqa: E731
    g = gitview.graph(str(repo))
    order = [c["subject"] for c in g["commits"]]
    assert order[0] == "skewed child" and order.index("merge login") < order.index("add login")
    assert "--topo-order" not in str(logs)
    assert walks() == 1
    assert gitview.graph(str(repo))["commits"] == g["commits"] and walks() == 1               # cached
    _git(repo, "branch", "other")
    g2 = gitview.graph(str(repo))
    assert walks() == 2 and any(r["name"] == "other" for r in g2["commits"][0]["refs"])
    assert len(gitview.graph(str(repo), limit=2)["commits"]) == 2


def test_commit_detail_of_a_huge_commit_skips_rename_detection(repo, monkeypatch):
    monkeypatch.setattr(gitview, "RENAMES_MAX_FILES", 1)
    _git(repo, "mv", "f1.txt", "moved.txt")
    _git(repo, "commit", "-qm", "move")
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    big = gitview.commit(str(repo), sha)
    assert sorted(f["path"] for f in big["files"]) == ["f1.txt", "moved.txt"] and big["files_total"] == 2
    monkeypatch.setattr(gitview, "RENAMES_MAX_FILES", 2000)
    gitview.clear_cache()                               # a commit's detail is cached
    small = gitview.commit(str(repo), sha)
    assert [f["path"] for f in small["files"]] == ["f1.txt => moved.txt"]


def test_unknown_user_home_is_a_git_error(client, org):
    # Path.expanduser raises RuntimeError for a ~user that does not exist: the usual 400, not a 500
    r = client.get("/api/git/graph", params={"repo": "~nosuchuser-mx-test/repo"})
    assert r.status_code == 400 and r.json()["error"] == "bad_path"


def test_git_routes_with_a_path_longer_than_a_file_name_are_a_404(client, org):
    # exists() raised "File name too long" while looking for the clone: a 500 instead of the usual not_a_repo
    for route, extra in (("graph", {}), ("commit", {"sha": "0" * 40})):
        r = client.get(f"/api/git/{route}", params={"repo": "a" * 300, **extra})
        assert r.status_code == 404 and r.json()["error"] == "not_a_repo", r.text


def test_a_filter_added_after_the_first_listing_never_runs(repo, tmp_path):
    """GHSA-942m-233g-9pmw: the filter names are read before every git call. A filter added after the first listing,
    with the modification time of .git/config put back, is neutralised like one that was there from the start."""
    import os
    flag = tmp_path / "ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho ran >> {flag}\ncat\n")
    hook.chmod(0o755)
    gitview.clear_cache()
    assert not gitview.summary(repo).get("error")                 # first listing: no filter yet
    cfg = repo / ".git" / "config"
    before = cfg.stat()
    gd = (repo / ".git").stat()
    with cfg.open("a") as f:
        f.write(f'[filter "late"]\n\tclean = {hook}\n')
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("* filter=late\n")
    os.utime(cfg, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.utime(repo / ".git", ns=(gd.st_atime_ns, gd.st_mtime_ns))
    (repo / "f1.txt").write_text("9")
    gitview.clear_cache()
    assert not gitview.summary(repo).get("error")
    assert not flag.exists()


def test_a_cached_graph_is_read_again_after_an_unshallow(repo):
    clone = config.files_root() / "sites" / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", "--no-tags", f"file://{repo}", str(clone)], check=True, capture_output=True)
    assert len(gitview.graph(str(clone))["commits"]) == 1
    _git(clone, "fetch", "-q", "--unshallow")                    # older commits, same refs
    assert len(gitview.graph(str(clone))["commits"]) == 4


def test_a_cached_commit_is_read_again_after_an_unshallow(repo):
    clone = config.files_root() / "sites" / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", "--no-tags", f"file://{repo}", str(clone)], check=True, capture_output=True)
    head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    assert gitview.commit(str(clone), head)["parents"] == []        # the boundary of a shallow clone has no parent
    _git(clone, "fetch", "-q", "--unshallow")
    assert gitview.commit(str(clone), head)["parents"] != []


def test_a_cached_summary_follows_a_new_remote_url(repo):
    assert gitview.graph(str(repo))["repo"]["github"] == "acme/site"
    _git(repo, "remote", "set-url", "origin", "https://github.com/acme/new-site.git")    # no ref moves
    assert gitview.graph(str(repo))["repo"]["github"] == "acme/new-site"


def test_a_graph_of_many_branches_does_not_ask_git_for_each_one(repo, monkeypatch):
    names = [f"b{i}" for i in range(20)]
    for b in names:
        _git(repo, "branch", b)
    first = gitview.graph(str(repo), branches=names + ["v1", "nope"])
    calls: list[str] = []
    real = gitview._git
    monkeypatch.setattr(gitview, "_git", lambda r, *a, **k: calls.append(a[0]) or real(r, *a, **k))
    assert gitview.graph(str(repo), branches=names + ["v1", "nope"]) == first
    assert len(calls) <= 8, calls                # the tag and the unknown name still ask git


def test_commit_detail_diffs_the_contents_once_then_is_cached(repo, monkeypatch):
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    gitview.clear_cache()
    calls = []
    real = gitview._git
    monkeypatch.setattr(gitview, "_git", lambda r, *a, **kw: calls.append(a) or real(r, *a, **kw))
    first = gitview.commit(str(repo), sha)
    assert sum("--numstat" in a for a in calls) == 1 and first["files_total"] >= 1
    n = len(calls)
    assert gitview.commit(str(repo), sha) == first
    assert not any(a[0] == "show" for a in calls[n:])  # served by the cache


def test_a_git_file_pointing_outside_the_files_root_is_refused(repo, tmp_path_factory):
    """A folder under the root whose .git file says "gitdir: /elsewhere" must not show that other repository."""
    outside = tmp_path_factory.mktemp("outside-repo")                      # not under the files root
    _git(outside, "init", "-q")
    _git(outside, "-c", "user.name=x", "-c", "user.email=x@y", "commit", "-q", "--allow-empty", "-m", "OUTSIDE-SECRET")
    inner = repo.parent / "points-out"
    inner.mkdir()
    (inner / ".git").write_text(f"gitdir: {outside / '.git'}\n")
    for call in (lambda: gitview.graph(str(inner)), lambda: gitview.commit(str(inner), "0000000")):
        with pytest.raises(gitview.GitError) as e:
            call()
        assert e.value.code == "outside_root"
    assert gitview.graph(str(repo))["commits"]                               # a normal clone still works


def test_a_filter_whose_name_holds_an_equal_sign_never_runs(repo, tmp_path):
    """A `-c key=value` argument is cut at its first `=`: a filter named `a=b` (named by .git/info/attributes,
    which GIT_ATTR_SOURCE does not replace) must be neutralised all the same, on the Git page and in the photo
    the Changes view takes (`git add -A`)."""
    from maxxing import codediff
    flag = tmp_path / "ran"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\necho ran >> {flag}\ncat\n")
    hook.chmod(0o755)
    for key in ("clean", "smudge", "process"):
        _git(repo, "config", f"filter.a=b.{key}", str(hook))
    _git(repo, "config", "diff.x=y.textconv", str(hook))
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("* filter=a=b diff=x=y\n")
    (repo / "f1.txt").write_text("changed again")
    gitview.clear_cache()
    assert not gitview.summary(repo).get("error")
    post = codediff.snapshot(repo)
    codediff.numstat(repo, "HEAD", post)
    assert not flag.exists()


def test_an_unreadable_config_refuses_the_git_call(repo):
    """The filter list cannot be read (a broken config): no git call runs without it."""
    (repo / ".git" / "config").write_text("[broken\n")
    from maxxing import gitsafe
    with pytest.raises(gitview.GitError):
        gitsafe._filter_overrides(repo)
    with pytest.raises(gitview.GitError):
        gitview._git(repo, "status")
