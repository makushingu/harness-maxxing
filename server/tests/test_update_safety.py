"""`maxxing update` never loses what ran before: the branch, uncommitted edits, the web/dist edits set aside."""
from __future__ import annotations

import subprocess

import pytest

from maxxing import cmd_core, config, customs, smartupdate
from test_cmd_core import _git, env, repos, run_cli  # noqa: F401  (fixtures)
from test_customs import _head, _upstream_release, code  # noqa: F401  (fixtures)


def _rev(repo, ref):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", ref], capture_output=True, text=True).stdout.strip()


def _with_web_file(code):
    clone, work = code["clone"], code["work"]
    (work / "web" / "dist").mkdir(parents=True)
    (work / "web" / "dist" / "app.js").write_text("v1\n")
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "-m", "web", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)
    _git("pull", "-q", "origin", "main", cwd=clone)


def _broken_release(monkeypatch):
    cmd_core.UNIT_PATH.write_text("[Unit]\n")
    monkeypatch.setattr(cmd_core, "systemctl", lambda *a, timeout=60: (0, "ok"))
    monkeypatch.setattr(cmd_core, "_healthy", lambda version, wait=45: False)


def test_branch_switch_that_does_not_start_rolls_back_to_the_running_branch(code, monkeypatch, capsys):
    """`--branch dev` with a dev release that does not start: back on main at the commit that ran."""
    clone, work = code["clone"], code["work"]
    before = _head(clone)
    _git("checkout", "-q", "-b", "dev", cwd=work)
    (work / "server" / "maxxing" / "__init__.py").write_text('__version__ = "1.9.0"\n')
    (work / "broken.txt").write_text("does not start\n")
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "-m", "dev 1.9.0", cwd=work)
    _git("push", "-q", "origin", "dev", cwd=work)
    _broken_release(monkeypatch)
    assert run_cli("update", "--branch", "dev") == 4
    assert "rolled back" in capsys.readouterr().out
    assert _head(clone) == before and not (clone / "broken.txt").exists()
    branch = subprocess.run(["git", "-C", str(clone), "rev-parse", "--abbrev-ref", "HEAD"],
                            capture_output=True, text=True).stdout.strip()
    assert branch == "main"
    assert _rev(clone, "dev") == _rev(clone, "origin/dev")        # the local dev branch is not rewritten


def test_rollback_refuses_to_destroy_uncommitted_changes(code, capsys):
    clone, work = code["clone"], code["work"]
    _upstream_release(work, "1.1.0", extra="feature.txt")
    assert run_cli("update") == 0
    after = _head(clone)
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 99\nNAME = 'wip'\n")   # work in progress
    assert run_cli("update", "--rollback", "--no-restart") == 1
    out = capsys.readouterr().out
    assert "nothing changed" in out
    assert "stash push" in out and "custom save" not in out    # a customization saved now would be rolled back
    assert "LIMIT = 99" in (clone / "server/maxxing/rules.py").read_text()
    assert _head(clone) == after
    _git("stash", "push", "-u", "-q", "-m", "before rollback", cwd=clone)   # the advice, followed
    assert run_cli("update", "--rollback", "--no-restart") == 0
    assert not (clone / "feature.txt").exists()
    _git("stash", "pop", "-q", cwd=clone)
    assert "LIMIT = 99" in (clone / "server/maxxing/rules.py").read_text()


def test_rollback_stops_when_git_status_fails(code, capsys, monkeypatch):
    """git status timing out or failing is not a clean tree: the rollback changes nothing."""
    clone, work = code["clone"], code["work"]
    _upstream_release(work, "1.1.0", extra="feature.txt")
    assert run_cli("update") == 0
    after = _head(clone)
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 99\nNAME = 'wip'\n")
    real = customs.git
    monkeypatch.setattr(customs, "git", lambda *a, **k: (128, "fatal: index file corrupt") if a[:1] == ("status",)
                        else real(*a, **k))
    assert run_cli("update", "--rollback", "--no-restart") == 1
    assert "nothing changed" in capsys.readouterr().out
    assert "LIMIT = 99" in (clone / "server/maxxing/rules.py").read_text() and _head(clone) == after


def test_conflict_puts_the_web_edits_back(code, capsys):
    """'nothing changed' on a conflict also means the edits of web/ are back in place, not left in a stash."""
    clone, work = code["clone"], code["work"]
    _with_web_file(code)
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    _upstream_release(work, "1.2.0", rules="LIMIT = 20\nNAME = 'product'\n")      # conflicts
    (clone / "web" / "dist" / "app.js").write_text("my hot fix\n")
    assert run_cli("update") == 3
    assert "nothing changed" in capsys.readouterr().out
    assert (clone / "web" / "dist" / "app.js").read_text() == "my hot fix\n"
    assert subprocess.run(["git", "-C", str(clone), "stash", "list"], capture_output=True, text=True).stdout == ""


def test_failed_auto_save_puts_the_web_edits_back(code, monkeypatch, capsys):
    """The update stops because the uncommitted changes cannot be saved: the web/ edits it set aside are back."""
    clone, work = code["clone"], code["work"]
    _with_web_file(code)
    _upstream_release(work, "1.2.0")
    (clone / "web" / "dist" / "app.js").write_text("my hot fix\n")
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")

    def boom(*a, **k):
        raise customs.CustomError("nope")
    monkeypatch.setattr(customs, "save", boom)
    assert run_cli("update") == 1
    assert "cannot be kept" in capsys.readouterr().out
    assert (clone / "web" / "dist" / "app.js").read_text() == "my hot fix\n"
    assert subprocess.run(["git", "-C", str(clone), "stash", "list"], capture_output=True, text=True).stdout == ""


def test_health_rollback_puts_the_web_edits_back(code, monkeypatch, capsys):
    clone, work = code["clone"], code["work"]
    _with_web_file(code)
    before = _head(clone)
    _upstream_release(work, "1.3.0", extra="feature.txt")
    (clone / "web" / "dist" / "app.js").write_text("my hot fix\n")
    _broken_release(monkeypatch)
    assert run_cli("update") == 4
    assert "rolled back" in capsys.readouterr().out
    assert _head(clone) == before and (clone / "web" / "dist" / "app.js").read_text() == "my hot fix\n"


def _branch(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
                          capture_output=True, text=True).stdout.strip()


def _push_dev(work, version, rules=None):
    if _branch(work) != "dev":
        _git("checkout", "-q", "-B", "dev", cwd=work)
    (work / "server" / "maxxing" / "__init__.py").write_text(f'__version__ = "{version}"\n')
    if rules is not None:
        (work / "server" / "maxxing" / "rules.py").write_text(rules)
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "-m", f"dev {version}", cwd=work)
    _git("push", "-q", "origin", "dev", cwd=work)


def test_detached_start_rollback_does_not_move_main(code, monkeypatch, capsys):
    """A branch under test checked out detached, then `--branch main` that does not start: back on the detached
    commit, and main is not rewritten to it (its test commits would then pass for customizations)."""
    clone, work = code["clone"], code["work"]
    (clone / "test.txt").write_text("branch under test\n")
    _git("add", "-A", cwd=clone)
    _git("commit", "-q", "-m", "test branch", cwd=clone)
    tested = _head(clone)
    _git("checkout", "-q", "--detach", tested, cwd=clone)
    _git("branch", "-q", "-f", "main", "origin/main", cwd=clone)
    _upstream_release(work, "1.4.0", extra="feature.txt")
    _broken_release(monkeypatch)
    assert run_cli("update", "--branch", "main") == 4
    assert _head(clone) == tested and _branch(clone) == "HEAD"
    assert _rev(clone, "main") != tested


def test_rollback_after_a_branch_switch_goes_back_to_the_branch_that_ran(code, capsys):
    clone, work = code["clone"], code["work"]
    before = _head(clone)
    _push_dev(work, "1.9.0")
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    assert _branch(clone) == "dev"
    assert run_cli("update", "--rollback", "--no-restart") == 0
    assert _branch(clone) == "main" and _head(clone) == before
    assert _rev(clone, "dev") == _rev(clone, "origin/dev")        # dev is not rewritten to main's commit


def test_rollback_stops_when_the_branch_that_ran_cannot_be_checked_out(code, capsys, tmp_path):
    """main is checked out in another worktree: the rollback changes nothing instead of resetting dev to main."""
    clone, work = code["clone"], code["work"]
    _push_dev(work, "1.9.0")
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    dev = _head(clone)
    _git("worktree", "add", "-q", str(tmp_path / "other"), "main", cwd=clone)
    assert run_cli("update", "--rollback", "--no-restart") == 1
    assert "nothing changed" in capsys.readouterr().out
    assert _branch(clone) == "dev" and _rev(clone, "dev") == dev


def test_auto_rollback_that_cannot_check_out_does_not_claim_it_rolled_back(code, monkeypatch, capsys, tmp_path):
    """`--branch dev` does not start and main got checked out in another worktree meanwhile: the code cannot go
    back, so no restart on the failed release, no "rolled back" message, a FAIL and a notification instead."""
    clone, work = code["clone"], code["work"]
    before = _head(clone)
    _push_dev(work, "1.9.0")
    cmd_core.UNIT_PATH.write_text("[Unit]\n")
    restarts, notes = [], []
    monkeypatch.setattr(cmd_core, "systemctl", lambda *a, timeout=60: (restarts.append(a), (0, "ok"))[1])
    monkeypatch.setattr(cmd_core, "_notify", notes.append)

    def unhealthy(version, wait=45):
        _git("worktree", "add", "-q", str(tmp_path / "other"), "main", cwd=clone)
        return False
    monkeypatch.setattr(cmd_core, "_healthy", unhealthy)
    assert run_cli("update", "--branch", "dev") == 4
    out = capsys.readouterr().out
    assert _branch(clone) == "dev" and _head(clone) != before
    assert "rolled back to" not in out and "could not roll back" in out
    assert len([a for a in restarts if a[0] == "restart"]) == 1      # the failed start only, no restart after
    assert len(notes) == 1 and "could not be rolled back" in notes[0]
    assert customs.pending()["rollback_failed"] is True


def test_a_customization_left_on_an_old_local_branch_is_not_brought_back(code, capsys):
    """The target branch is rebuilt from upstream + what runs: a commit found only on the old local copy is named
    (with the way to bring it back) and kept under a backup ref, never replayed silently."""
    clone, work = code["clone"], code["work"]
    _push_dev(work, "1.9.0")
    _git("fetch", "-q", "origin", "dev", cwd=clone)
    _git("checkout", "-q", "-b", "dev", "--track", "origin/dev", cwd=clone)
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    stale = _head(clone)
    _git("checkout", "-q", "main", cwd=clone)
    _push_dev(work, "1.9.1")
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    out = capsys.readouterr().out
    assert 'customization "Raise the limit" of the old local branch dev is not carried' in out
    assert _branch(clone) == "dev" and _head(clone) == _rev(clone, "origin/dev")
    assert "LIMIT = 10" in (clone / "server/maxxing/rules.py").read_text()
    assert _rev(clone, "refs/maxxing/before-switch/dev") == stale


def test_switching_back_does_not_bring_back_a_dropped_customization(code, capsys):
    clone, work = code["clone"], code["work"]
    (clone / "server" / "maxxing" / "extra.py").write_text("X = 1\n")
    it = customs.save("Add extra")
    _push_dev(work, "1.9.0")
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    assert run_cli("update", "--branch", "main", "--no-restart") == 0
    assert [c["id"] for c in customs.list_customs()] == [it["id"]]
    assert run_cli("custom", "drop", it["id"]) == 0
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    assert _branch(clone) == "dev" and customs.list_customs() == []
    assert not (clone / "server/maxxing/extra.py").exists()


def test_branch_switch_with_a_customization_already_in_the_target_branch(code, capsys):
    """The customization was merged upstream into dev (another commit): the switch drops it, no false conflict."""
    clone, work = code["clone"], code["work"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    _git("checkout", "-q", "-b", "dev", cwd=work)
    (work / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    _git("commit", "-q", "-am", "Raise the limit (merged)", cwd=work)
    _push_dev(work, "1.9.0")
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    assert 'customization "Raise the limit" is now included in branch dev' in capsys.readouterr().out
    assert _branch(clone) == "dev" and _head(clone) == _rev(clone, "origin/dev")
    assert customs.list_customs() == [] and "LIMIT = 50" in (clone / "server/maxxing/rules.py").read_text()


def test_rollback_keeps_a_customization_saved_after_the_update(code, capsys):
    clone, work, ws = code["clone"], code["work"], code["ws"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    before = _head(clone)
    _upstream_release(work, "1.1.0", extra="feature.txt")
    assert run_cli("update", "--no-restart") == 0
    (clone / "server" / "maxxing" / "extra.py").write_text("X = 1\n")
    customs.save("Add extra")
    assert run_cli("update", "--rollback", "--no-restart") == 0
    assert 'customization "Add extra" kept' in capsys.readouterr().out
    assert _rev(clone, "HEAD~1") == before and not (clone / "feature.txt").exists()
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit", "Add extra"]
    assert (clone / "server/maxxing/extra.py").exists()
    _upstream_release(work, "1.2.0")
    assert run_cli("update", "--no-restart") == 0                 # the next update keeps its patch
    assert len(list((ws / "customizations").glob("*.patch"))) == 2


def test_rollback_after_a_branch_switch_keeps_the_changes_it_auto_saved(code, capsys):
    clone, work = code["clone"], code["work"]
    before = _head(clone)
    _push_dev(work, "1.9.0")
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 99\nNAME = 'product'\n")   # not saved yet
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    assert run_cli("update", "--rollback", "--no-restart") == 0
    assert _branch(clone) == "main" and _rev(clone, "HEAD~1") == before
    assert "LIMIT = 99" in (clone / "server/maxxing/rules.py").read_text()
    assert [c["title"] for c in customs.list_customs()] == ["Unsaved changes found by the update"]


def test_rollback_refuses_when_a_later_customization_does_not_fit_the_old_code(code, capsys):
    clone, work = code["clone"], code["work"]
    _upstream_release(work, "1.1.0", rules="LIMIT = 20\nNAME = 'product'\n")
    assert run_cli("update", "--no-restart") == 0
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 30\nNAME = 'product'\n")
    customs.save("Raise the limit")
    after = _head(clone)
    assert run_cli("update", "--rollback", "--no-restart") == 1
    assert "nothing changed" in capsys.readouterr().out
    assert _head(clone) == after and _branch(clone) == "main" and customs.dirty_files() == []
    assert "LIMIT = 30" in (clone / "server/maxxing/rules.py").read_text()


def test_an_interrupted_update_keeps_its_rollback_point_and_notes(code, monkeypatch, capsys):
    """Killed after the code moved: the re-run (new code, so a new __version__) resumes from what ran before."""
    clone, work = code["clone"], code["work"]
    before = _head(clone)
    (work / "docs" / "upgrade").mkdir(parents=True)
    (work / "docs" / "upgrade" / "1.1.0.md").write_text("# Upgrade notes - 1.1.0\n\nAdd a line to memory.md.\n")
    _upstream_release(work, "1.1.0", extra="feature.txt")

    def killed():
        raise KeyboardInterrupt
    monkeypatch.setattr(cmd_core, "_sync_deps", killed)
    monkeypatch.setattr(cmd_core, "__version__", "1.0.0")
    with pytest.raises(KeyboardInterrupt):
        run_cli("update", "--no-restart")
    assert (clone / "feature.txt").exists()
    monkeypatch.setattr(cmd_core, "_sync_deps", lambda: (True, ""))
    monkeypatch.setattr(cmd_core, "__version__", "1.1.0")      # the re-run imports the new code
    capsys.readouterr()
    assert run_cli("update", "--no-restart", "--smart") == 0
    out = capsys.readouterr().out
    assert "the last update was interrupted" in out and "Workspace upgrade notes 1.0.0 -> 1.1.0" in out
    assert smartupdate._read(smartupdate.AFTER)["from"] == "1.0.0"
    assert _rev(clone, customs.PRE_UPDATE_REF) == before
    assert not (config.STATE / cmd_core.IN_PROGRESS).exists()
    assert run_cli("update", "--rollback", "--no-restart") == 0
    assert _head(clone) == before


def test_conflict_with_web_edits_prints_instructions_that_work(code, capsys):
    """The web/ edits are back in place after a conflict: the printed instructions set them aside again first,
    else git refuses the rebase (unstaged changes)."""
    clone, work = code["clone"], code["work"]
    _with_web_file(code)
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    _upstream_release(work, "1.2.0", rules="LIMIT = 20\nNAME = 'product'\n")
    (clone / "web" / "dist" / "app.js").write_text("my hot fix\n")
    assert run_cli("update") == 3
    out = capsys.readouterr().out
    cmd = next(ln.strip() for ln in out.splitlines() if ln.strip().startswith(f"cd {clone} && "))
    r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
    assert "unstaged changes" not in r.stderr + r.stdout
    assert customs.rebase_in_progress() and customs.conflicts() == ["server/maxxing/rules.py"]


def test_branch_switch_rollback_keeps_the_auto_saved_changes_running(code, monkeypatch, capsys):
    """Uncommitted changes auto-saved on the new branch come back with the rollback (same customization)."""
    clone, work = code["clone"], code["work"]
    before = _head(clone)
    _push_dev(work, "1.9.0")
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 99\nNAME = 'product'\n")   # not saved yet
    _broken_release(monkeypatch)
    assert run_cli("update", "--branch", "dev") == 4
    assert _branch(clone) == "main" and _rev(clone, "HEAD~1") == before
    assert "LIMIT = 99" in (clone / "server/maxxing/rules.py").read_text()
    assert [c["title"] for c in customs.list_customs("main")] == ["Unsaved changes found by the update"]
    assert _rev(clone, customs.PRE_UPDATE_REF) == _head(clone)


def test_branch_switch_carries_the_customizations(code, capsys):
    """`--branch dev` from main with a customization: it runs on dev too (it stayed behind on main)."""
    clone, work = code["clone"], code["work"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    it = customs.save("Raise the limit")
    _push_dev(work, "1.9.0")
    assert run_cli("update", "--branch", "dev", "--no-restart") == 0
    assert "1 customization(s) carried to branch dev" in capsys.readouterr().out
    assert _branch(clone) == "dev"
    assert [c["id"] for c in customs.list_customs("dev")] == [it["id"]]
    assert "LIMIT = 50" in (clone / "server" / "maxxing" / "rules.py").read_text()
    assert run_cli("update", "--no-restart") == 0                       # the next update keeps it, once
    assert [c["id"] for c in customs.list_customs("dev")] == [it["id"]]


def test_branch_switch_with_a_customization_that_does_not_fit_changes_nothing(code, capsys):
    clone, work = code["clone"], code["work"]
    (clone / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    customs.save("Raise the limit")
    before = _head(clone)
    _push_dev(work, "1.9.0", rules="LIMIT = 20\nNAME = 'dev'\n")       # conflicts with the customization
    assert run_cli("update", "--branch", "dev", "--no-restart") == 3
    out = capsys.readouterr().out
    assert "cannot be carried to branch dev" in out and "nothing changed" in out
    assert _branch(clone) == "main" and _head(clone) == before
    assert "LIMIT = 50" in (clone / "server" / "maxxing" / "rules.py").read_text()
