"""Customizations (local commits on the product code) and the careful update."""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from maxxing import cmd_core, config, customs
from test_cmd_core import _git, env, repos, run_cli  # noqa: F401  (fixtures)


def _head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


@pytest.fixture
def code(env, repos, monkeypatch):
    """The install directory = a clone of origin with a tracked server file; a workspace."""
    work, clone = repos["work"], repos["clone"]
    (work / "server" / "maxxing").mkdir(parents=True)
    (work / "server" / "maxxing" / "__init__.py").write_text('__version__ = "1.0.0"\n')
    (work / "server" / "maxxing" / "rules.py").write_text("LIMIT = 10\nNAME = 'product'\n")
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "-m", "rules", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)
    _git("pull", "-q", "origin", "main", cwd=clone)
    env["ws"].mkdir()
    config.update_config(workspace=str(env["ws"]))
    monkeypatch.setattr(config, "CODE", clone)
    monkeypatch.setattr(cmd_core, "uv_bin", lambda: "/fake/uv")
    real = cmd_core.run
    monkeypatch.setattr(cmd_core, "run", lambda cmd, **kw: real(cmd, **kw) if cmd[0] == "git" else (0, ""))
    monkeypatch.setattr(cmd_core, "_healthy", lambda version, wait=45: True)
    return {**repos, "ws": env["ws"]}


def _upstream_release(work, version, rules=None, extra=None):
    (work / "server" / "maxxing" / "__init__.py").write_text(f'__version__ = "{version}"\n')
    if rules is not None:
        (work / "server" / "maxxing" / "rules.py").write_text(rules)
    if extra:
        (work / extra).write_text("new upstream file\n")
    cl = (work / "CHANGELOG.md").read_text().replace("# Changelog\n\n", f"# Changelog\n\n## {version}\n- release {version}\n\n", 1)
    (work / "CHANGELOG.md").write_text(cl)
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "-m", version, cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)


def test_save_records_commit_registry_and_patch(code, capsys):
    clone, ws = code["clone"], code["ws"]
    assert run_cli("custom", "save", "nothing") == 1                       # no change yet
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    assert run_cli("custom", "save", "Raise the limit to 50", "--why", "the user runs many sessions") == 0
    items = customs.list_customs()
    assert len(items) == 1 and items[0]["title"] == "Raise the limit to 50"
    assert items[0]["why"] == "the user runs many sessions" and items[0]["files"] == ["server/maxxing/rules.py"]
    reg = (ws / "CUSTOMIZATIONS.md").read_text()
    assert "## Raise the limit to 50" in reg and items[0]["id"] in reg and "server/maxxing/rules.py" in reg
    patches = list((ws / "customizations").glob("*.patch"))
    assert len(patches) == 1 and "LIMIT = 50" in patches[0].read_text()
    assert customs.dirty_files() == []
    # the shipped build of the web UI is never a customization (its sources are)
    (clone / "web" / "dist").mkdir(parents=True)
    (clone / "web" / "dist" / "x.js").write_text("x")
    assert run_cli("custom", "save", "UI tweak") == 1
    assert "web/dist" in capsys.readouterr().out
    (clone / "web" / "dist" / "x.js").unlink()
    (clone / "web" / "src").mkdir()
    (clone / "web" / "src" / "x.ts").write_text("x")
    assert run_cli("custom", "save", "UI tweak", "--why", "bigger buttons") == 0
    assert customs.list_customs()[-1]["files"] == ["web/src/x.ts"]


def test_quoted_web_paths_are_still_refused(code, capsys):
    clone = code["clone"]
    (clone / "web" / "dist").mkdir(parents=True)
    (clone / "web" / "dist" / "café x.js").write_text("x")
    assert customs.dirty_files() == ["web/dist/café x.js"]
    with pytest.raises(customs.CustomError, match="web/dist"):
        customs.save("UI tweak")
    (clone / "web" / "dist" / "café x.js").unlink()
    (clone / "server" / "maxxing" / "rules.py").rename(clone / "server" / "maxxing" / "règles.py")
    customs.git("add", "-A", check=True)
    assert set(customs.dirty_files()) == {"server/maxxing/règles.py", "server/maxxing/rules.py"}

def test_update_carries_customizations_over(code, capsys):
    clone, work, ws = code["clone"], code["work"], code["ws"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit", "many sessions")
    _upstream_release(work, "1.1.0", extra="feature.txt")                  # no overlap
    assert run_cli("update", "--check") == 0
    assert "will be carried over: Raise the limit" in capsys.readouterr().out
    assert run_cli("update") == 0
    out = capsys.readouterr().out
    assert "1 customization(s) carried over" in out and "release 1.1.0" in out
    assert (clone / "feature.txt").exists() and "LIMIT = 50" in (clone / "server/maxxing/rules.py").read_text()
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit"]
    assert customs.pending() is None and (ws / "CUSTOMIZATIONS.md").exists()


def test_conflict_changes_nothing_then_resume_after_claude_adapts(code, capsys):
    clone, work = code["clone"], code["work"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit", "many sessions")
    before = _head(clone)
    _upstream_release(work, "1.2.0", rules="LIMIT = 20\nNAME = 'product'\nMODE = 'fast'\n")
    assert run_cli("update") == 3
    out = capsys.readouterr().out
    assert "conflict with the new version 1.2.0" in out and "nothing changed" in out
    assert _head(clone) == before and not customs.rebase_in_progress()   # untouched
    p = customs.pending()
    assert p["reason"] == "conflict" and p["conflicts"] == ["server/maxxing/rules.py"] and p["target_version"] == "1.2.0"
    assert run_cli("doctor") in (0, 1)
    assert "update pending: customizations conflict" in capsys.readouterr().out
    # what Claude does (skill maxxing-customize): rebase, adapt, continue, resume
    customs.ensure_identity()                                           # done by save() / update anyway
    subprocess.run(["git", "-C", str(clone), "rebase", "origin/main"], capture_output=True)
    assert customs.rebase_in_progress() and customs.conflicts() == ["server/maxxing/rules.py"]
    assert run_cli("update", "--resume") == 1                            # not finished yet
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\nMODE = 'fast'\n")
    # exactly what Claude runs - plain git, no terminal, no editor configured
    subprocess.run(["git", "-C", str(clone), "add", "server/maxxing/rules.py"], check=True)
    r = subprocess.run(["git", "-C", str(clone), "rebase", "--continue"], capture_output=True, text=True,
                       env={k: v for k, v in __import__("os").environ.items() if k not in ("EDITOR", "VISUAL", "GIT_EDITOR")}
                       | {"TERM": "dumb"})
    assert r.returncode == 0, r.stderr
    assert run_cli("update", "--resume") == 0
    assert customs.pending() is None
    assert "MODE = 'fast'" in (clone / "server/maxxing/rules.py").read_text()
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit"]


def test_unsaved_changes_are_auto_saved_by_the_update(code, capsys):
    clone, work = code["clone"], code["work"]
    (clone / "server" / "maxxing" / "hotfix.py").write_text("FIX = True\n")
    _upstream_release(work, "1.1.0", extra="feature.txt")
    assert run_cli("update") == 0
    assert "uncommitted change(s) saved as customization" in capsys.readouterr().out
    items = customs.list_customs()
    assert len(items) == 1 and items[0]["files"] == ["server/maxxing/hotfix.py"]
    assert (clone / "server/maxxing/hotfix.py").exists() and (clone / "feature.txt").exists()


def test_a_release_that_does_not_start_is_rolled_back(code, monkeypatch, capsys):
    clone, work = code["clone"], code["work"]
    before = _head(clone)
    _upstream_release(work, "1.3.0", extra="feature.txt")
    cmd_core.UNIT_PATH.write_text("[Unit]\n")
    monkeypatch.setattr(cmd_core, "systemctl", lambda *a, timeout=60: (0, "ok"))
    monkeypatch.setattr(cmd_core, "_healthy", lambda version, wait=45: False)
    assert run_cli("update") == 4
    assert "rolled back" in capsys.readouterr().out
    assert _head(clone) == before and not (clone / "feature.txt").exists()
    assert customs.pending()["reason"] == "health"
    monkeypatch.setattr(cmd_core, "_healthy", lambda version, wait=45: True)
    assert run_cli("update") == 0 and customs.pending() is None             # next try works


def test_rollback_and_drop(code, capsys):
    clone, work = code["clone"], code["work"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    first = customs.save("Raise the limit")["id"]
    (clone / "server" / "maxxing" / "extra.py").write_text("X = 1\n")
    customs.save("Add extra")
    before = _head(clone)
    _upstream_release(work, "1.1.0", extra="feature.txt")
    assert run_cli("update") == 0 and (clone / "feature.txt").exists()
    assert run_cli("update", "--rollback", "--no-restart") == 0
    assert _head(clone) == before and not (clone / "feature.txt").exists()
    assert run_cli("custom", "drop", first) == 0
    assert [c["title"] for c in customs.list_customs()] == ["Add extra"]
    assert "LIMIT = 10" in (clone / "server/maxxing/rules.py").read_text()
    assert run_cli("custom", "drop", "nope") == 1


def test_drop_needs_a_real_id_not_an_empty_or_tiny_prefix(code):
    """`custom drop ""` matched every commit (startswith("")) and silently removed the oldest customization."""
    clone = code["clone"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    (clone / "server" / "maxxing" / "extra.py").write_text("X = 1\n")
    customs.save("Add extra")
    first = customs.list_customs()[0]
    for cid in ("", first["commit"][:1], first["commit"][:3]):
        with pytest.raises(customs.CustomError):
            customs.drop(cid)
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit", "Add extra"]
    assert customs.drop(first["commit"][:7])["dropped"]["title"] == "Raise the limit"


def test_check_set_by_a_sha_prefix_is_kept_under_the_customization_id(code):
    """`custom check <sha prefix>` was stored under the prefix: list_customs never showed it, the update never ran it."""
    (code["clone"] / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    it = customs.list_customs()[0]
    customs.set_check(it["commit"][:8], "true")
    assert customs.check_overrides() == {it["id"]: "true"} and customs.list_customs()[0]["check"] == "true"
    customs.set_check(it["commit"][:8], "")
    assert customs.check_overrides() == {it["id"]: ""} and customs.list_customs()[0]["check"] == ""


def test_a_cleared_check_does_not_fall_back_to_the_commit_trailer(code):
    """`custom check ID ""` removes the check: the Check trailer written when it was saved no longer runs."""
    (code["clone"] / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit", check="grep -q 50 server/maxxing/rules.py")
    it = customs.list_customs()[0]
    assert it["check"].startswith("grep")
    customs.set_check(it["id"], "")
    assert customs.list_customs()[0]["check"] == ""


def test_a_git_failure_never_erases_the_exported_patches(code, monkeypatch):
    """git log failing (a lock, a timeout) read as "no customization": export erased the patches and the registry,
    and a backup made then had none."""
    ws = code["ws"]
    (code["clone"] / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    before = sorted(p.name for p in (ws / "customizations").glob("*.patch"))
    assert before and (ws / "CUSTOMIZATIONS.md").exists()
    real = customs.git
    monkeypatch.setattr(customs, "git", lambda *a, **k: (128, "fatal: index.lock") if a[0] in ("log", "format-patch")
                        else real(*a, **k))
    assert customs.export()["error"]
    assert sorted(p.name for p in (ws / "customizations").glob("*.patch")) == before
    assert (ws / "CUSTOMIZATIONS.md").exists()


def test_deeply_nested_checks_or_pending_files_read_as_absent(code):
    customs._checks_path().parent.mkdir(parents=True, exist_ok=True)
    customs._checks_path().write_text("[" * 200_000)
    customs.pending_path().parent.mkdir(parents=True, exist_ok=True)
    customs.pending_path().write_text("[" * 200_000)
    assert customs.check_overrides() == {} and customs.pending() is None
    assert customs.list_customs() == []


def test_restore_on_a_fresh_install(code, tmp_path, monkeypatch, capsys):
    clone, ws = code["clone"], code["ws"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit", "many sessions")
    fresh = tmp_path / "fresh"
    _git("clone", "-q", "-b", "main", str(code["origin"]), str(fresh), cwd=tmp_path)
    monkeypatch.setattr(config, "CODE", fresh)                            # new server, workspace restored
    assert run_cli("custom", "restore") == 0
    assert "1 customization(s) applied" in capsys.readouterr().out
    assert "LIMIT = 50" in (fresh / "server/maxxing/rules.py").read_text()
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit"]
    assert run_cli("custom", "restore") == 0                               # idempotent
    assert "0 customization(s) applied" in capsys.readouterr().out


def test_status_json(code, capsys):
    (code["clone"] / "server" / "maxxing" / "rules.py").write_text("LIMIT = 1\n")
    assert run_cli("custom", "status", "--json") == 0
    st = json.loads(capsys.readouterr().out)
    assert st["git"] and st["dirty"] == ["server/maxxing/rules.py"] and st["customs"] == []


def test_version_card_cached_until_the_clone_changes(code, monkeypatch):
    import time as _time

    from maxxing.api import system as system_api
    system_api._ver.update(at=_time.time(), busy=False)            # no remote check here
    calls = []
    real = customs.list_customs
    monkeypatch.setattr(customs, "list_customs", lambda branch=None, **kw: calls.append(1) or real(branch, **kw))
    v = system_api.version_info()
    assert v["custom"]["count"] == 0 and v["commit"] and len(calls) == 1
    assert system_api.version_info()["commit"] == v["commit"] and len(calls) == 1     # cached
    rules = code["clone"] / "server" / "maxxing" / "rules.py"
    rules.write_text("LIMIT = 50\nNAME = 'product'\n")
    assert run_cli("custom", "save", "Raise the limit", "--why", "more sessions") == 0  # commits: HEAD ref moves
    v2 = system_api.version_info()
    assert v2["custom"]["count"] == 1 and v2["custom"]["titles"] == ["Raise the limit"] and v2["commit"] != v["commit"]
    rules.write_text("LIMIT = 60\n")                                                   # uncommitted edit
    monkeypatch.setattr(system_api, "LOCAL_TTL", 0)
    assert system_api.version_info()["custom"]["dirty"] == 1


def _rewrite_upstream(work):
    """The maintainers rewrite the whole history (new authors, same code), with no common ancestor left."""
    env = {**os.environ, "GIT_AUTHOR_NAME": "Maintainer", "GIT_AUTHOR_EMAIL": "maintainer@example.com",
           "GIT_COMMITTER_NAME": "Maintainer", "GIT_COMMITTER_EMAIL": "maintainer@example.com"}

    def git(*a):
        return subprocess.run(["git", "-C", str(work), *a], check=True, env=env, capture_output=True, text=True).stdout.strip()
    parent = None
    for sha in git("rev-list", "--reverse", "main").split():
        msg = git("log", "-1", "--format=%B", sha) or "commit"
        parent = git("commit-tree", f"{sha}^{{tree}}", *(["-p", parent] if parent else []), "-m", msg)
    git("reset", "-q", "--hard", parent)
    _git("push", "-q", "-f", "origin", "main", cwd=work)


def test_update_follows_a_rewritten_history(code, capsys):
    clone, work = code["clone"], code["work"]
    _upstream_release(work, "1.1.0")
    assert run_cli("update") == 0
    old = _head(clone)
    _rewrite_upstream(work)
    _upstream_release(work, "1.2.0", extra="feature.txt")
    capsys.readouterr()
    assert run_cli("update") == 0
    out = capsys.readouterr().out
    assert "rewritten upstream" in out and "release 1.2.0" in out
    assert _head(clone) == _head(work) != old and (clone / "feature.txt").exists()
    assert customs.list_customs() == []


def test_following_a_rewritten_history_keeps_a_file_edited_after_the_dirty_check(code, capsys, monkeypatch):
    """A tracked file edited between the uncommitted-changes check and the reset: the edit stays."""
    clone, work = code["clone"], code["work"]
    _upstream_release(work, "1.1.0")
    assert run_cli("update") == 0
    _rewrite_upstream(work)
    _upstream_release(work, "1.2.0", extra="feature.txt")
    real = cmd_core._git

    def late_edit(*a, **k):                            # the check saw a clean tree, the edit lands before the merge
        if a[:1] == ("merge",):
            (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 77\nNAME = 'edit'\n")
        return real(*a, **k)
    monkeypatch.setattr(cmd_core, "_git", late_edit)
    run_cli("update")
    assert "LIMIT = 77" in (clone / "server/maxxing/rules.py").read_text()


def test_customizations_survive_a_rewritten_history(code, capsys):
    clone, work, ws = code["clone"], code["work"], code["ws"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit", "many sessions")
    _rewrite_upstream(work)
    _git("fetch", "-q", "origin", cwd=clone)
    # the old upstream commits are not taken for customizations, before the update either
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit"]
    _upstream_release(work, "1.2.0", extra="feature.txt")
    assert run_cli("update") == 0
    assert "1 customization(s) carried over" in capsys.readouterr().out
    assert (clone / "feature.txt").exists() and "LIMIT = 50" in (clone / "server/maxxing/rules.py").read_text()
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit"]
    patches = list((ws / "customizations").glob("*.patch"))
    assert len(patches) == 1 and "LIMIT = 50" in patches[0].read_text()
    log = subprocess.run(["git", "-C", str(clone), "log", "--format=%an"], capture_output=True, text=True).stdout.split("\n")
    assert "Maintainer" in log                                  # sits on the new history


def test_a_local_commit_is_never_dropped_for_a_rewritten_history(code, capsys):
    """Code that is no upstream version (a hand commit merged with upstream) is never reset away."""
    clone, work = code["clone"], code["work"]
    _rewrite_upstream(work)
    _git("fetch", "-q", "origin", cwd=clone)
    assert customs.same_code_upstream()
    (clone / "local.txt").write_text("mine\n")
    _git("add", "-A", cwd=clone)
    _git("commit", "-q", "-m", "local", cwd=clone)
    assert not customs.same_code_upstream()


def test_a_customization_merged_upstream_no_longer_blocks_the_update(code, capsys):
    """A customization upstream merged as another commit: hidden from the list (same content), and the update
    drops it with a rebase instead of failing on "cannot fast-forward" at every try."""
    clone, work, ws = code["clone"], code["work"], code["ws"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit", "many sessions")
    assert (ws / "CUSTOMIZATIONS.md").exists()
    _upstream_release(work, "1.1.0", extra="other.txt")       # upstream moved on before merging it
    (work / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "-m", "Raise the limit (merged)", cwd=work)
    _upstream_release(work, "1.2.0", extra="feature.txt")
    _git("fetch", "-q", "origin", cwd=clone)
    assert customs.list_customs() == []
    capsys.readouterr()
    assert run_cli("update") == 0
    assert "already included upstream" in capsys.readouterr().out
    assert (clone / "feature.txt").exists() and "LIMIT = 50" in (clone / "server/maxxing/rules.py").read_text()
    assert customs.same_code_upstream() and customs.list_customs() == []
    # the registry and the patches no longer list it (Claude and the backup read them; a new server would re-apply it)
    assert not (ws / "CUSTOMIZATIONS.md").exists() and not list(ws.glob("customizations/*.patch"))


def test_listing_the_customizations_runs_one_git_log_whatever_their_number(code, monkeypatch):
    clone = code["clone"]
    for i in range(3):
        (clone / "server" / "maxxing" / f"extra{i}.py").write_text(f"X = {i}\n")
        assert run_cli("custom", "save", f"Add extra {i}", "--why", "line one\n\nline two") == 0
    calls = []
    real = customs.git
    monkeypatch.setattr(customs, "git", lambda *a, **kw: calls.append(a[0]) or real(*a, **kw))
    items = customs.list_customs()
    assert [c["files"] for c in items] == [[f"server/maxxing/extra{i}.py"] for i in range(3)]
    assert all(c["why"].startswith("line one") for c in items)
    assert calls.count("diff-tree") == 0 and calls.count("log") == 1


def test_an_update_that_fails_before_the_code_moves_is_not_resumed_by_the_next_one(code, monkeypatch, capsys):
    clone, work = code["clone"], code["work"]
    _upstream_release(work, "1.1.0", extra="feature.txt")
    real, realc = cmd_core._git, customs.git
    monkeypatch.setattr(cmd_core, "_git", lambda *a, **k: (1, "fatal: Unable to create index.lock")
                        if a[:1] in (("merge",), ("reset",)) else real(*a, **k))
    monkeypatch.setattr(customs, "git", lambda *a, **k: (1, "locked") if a[:1] == ("rebase",) else realc(*a, **k))
    assert run_cli("update", "--no-restart") == 1
    assert not (clone / "feature.txt").exists()          # the code did not move
    assert not (config.STATE / cmd_core.IN_PROGRESS).exists()
    monkeypatch.setattr(cmd_core, "_git", real)
    monkeypatch.setattr(customs, "git", realc)
    _upstream_release(work, "1.2.0", extra="f2.txt")
    capsys.readouterr()
    run_cli("update", "--no-restart")
    assert "the last update was interrupted" not in capsys.readouterr().out


def test_a_second_update_cannot_run_during_the_first_one(code, monkeypatch, capsys):
    from maxxing import auto_update
    _upstream_release(code["work"], "1.1.0", extra="feature.txt")
    inner = []

    def sync():
        if not inner:
            inner.append(run_cli("update", "--no-restart"))
            inner.append(auto_update._update_running())
        return True, ""
    monkeypatch.setattr(cmd_core, "_sync_deps", sync)
    assert run_cli("update", "--no-restart") == 0
    assert inner == [1, True]
    assert "another update is running" in capsys.readouterr().out
    assert cmd_core.update_lock() is not None          # released at the end


@pytest.mark.parametrize("title, why", [("Raise\0 the limit", ""), ("Raise \ud800", ""), ("Raise", "x\udfff")],
                         ids=["nul", "surrogate-title", "surrogate-why"])
def test_a_title_or_reason_with_a_nul_or_lone_surrogate_is_a_clean_error(code, title, why):
    (code["clone"] / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    with pytest.raises(customs.CustomError, match="plain text"):
        customs.save(title, why)
    assert customs.list_customs() == []


def test_two_saves_at_once_keep_their_own_files(code):
    import threading
    clone = code["clone"]
    (clone / "a.py").write_text("a = 9\n")
    (clone / "b.py").write_text("b = 9\n")
    errs = []

    def save(title, f):
        try:
            customs.save(title, "w", [f])
        except Exception as e:                            # noqa: BLE001 - reported by the assert
            errs.append(repr(e))
    ts = [threading.Thread(target=save, args=("SA", "a.py")), threading.Thread(target=save, args=("SB", "b.py"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and {c["title"]: c["files"] for c in customs.list_customs()} == {"SA": ["a.py"], "SB": ["b.py"]}


def test_a_refused_save_leaves_nothing_staged_for_the_next_one(code):
    clone = code["clone"]
    (clone / "web" / "dist").mkdir(parents=True)
    (clone / "web" / "dist" / "x.js").write_text("x")
    (clone / "a.py").write_text("a = 5\n")
    with pytest.raises(customs.CustomError, match="web/dist"):
        customs.save("UI build")
    assert customs.git("diff", "--cached", "--name-only")[1].strip() == ""
    (clone / "web" / "dist" / "x.js").unlink()
    (clone / "b.py").write_text("b = 5\n")
    customs.save("Only b", "w", ["b.py"])
    assert customs.list_customs()[-1]["files"] == ["b.py"]


def test_save_and_drop_are_refused_while_an_update_runs(code):
    """An update holds update/lock while it resets HEAD and replays customizations: a save must not commit then."""
    clone = code["clone"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 99\nNAME = 'product'\n")
    head = _head(clone)
    lock = cmd_core.update_lock()
    assert lock is not None
    try:
        with pytest.raises(customs.CustomError, match="update is running"):
            customs.save("during the update", why="test")
        with pytest.raises(customs.CustomError, match="update is running"):
            customs.drop("whatever")
        assert _head(clone) == head
    finally:
        lock.close()
    customs.save("after the update", why="test")
    assert [it["title"] for it in customs.list_customs()] == ["after the update"]
