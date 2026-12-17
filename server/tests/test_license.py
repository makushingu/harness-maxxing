"""License: installs from before 2.0.0a87 (code of a signed archive) moving to the public git repository - including
a server whose OLD code installs this version from an archive. The optional key of a company is gone (no
activation, no command, no page): what an older version stored is forgotten at the move and never shown."""
from __future__ import annotations

import asyncio
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

import pytest

from maxxing import config, license
from test_cmd_core import _git, env, repos, run_cli  # noqa: F401  (fixtures)
from test_customs import _upstream_release, code  # noqa: F401  (fixture)


# ---- what the code of an install from before 2.0.0a87 did (it is no longer in this code) ---------------------
def _archive(work: Path, dest: Path) -> Path:
    subprocess.run(["git", "-C", str(work), "archive", "--format=tar.gz", "-o", str(dest), "HEAD"], check=True)
    return dest


def _licensed_install(tmp_path, work):
    """install.sh with a license key (before a87): the archive extracted, git init, origin/main = that commit."""
    d = tmp_path / "opt"
    d.mkdir()
    with tarfile.open(_archive(work, tmp_path / "first.tar.gz")) as t:
        t.extractall(d, filter="data")
    for args in (["init", "-q", "-b", "main"], ["add", "-A", "-f"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "first"],
                 ["update-ref", "refs/remotes/origin/main", "HEAD"]):
        subprocess.run(["git", "-C", str(d), *args], check=True, capture_output=True)
    return d


def _old_code_fetches_archive(opt: Path, work: Path) -> str:
    """The old `license.fetch_latest`: the newest signed archive (here: the files of `work`) imported as a commit on
    refs/remotes/origin/main, parent = the previous one."""
    ref = "refs/remotes/origin/main"
    with tempfile.TemporaryDirectory() as d:
        tree_dir, index = Path(d) / "tree", Path(d) / "index"
        tree_dir.mkdir()
        with tarfile.open(_archive(work, Path(d) / "r.tar.gz")) as t:
            t.extractall(tree_dir, filter="data")
        genv = {"GIT_INDEX_FILE": str(index), "GIT_WORK_TREE": str(tree_dir)}
        _g(opt, "--work-tree", str(tree_dir), "add", "-A", "-f", ".", env=genv)
        tree = _g(opt, "write-tree", env=genv)
    parent = _g(opt, "rev-parse", ref)
    ident = {"GIT_AUTHOR_NAME": "Harness Maxxing", "GIT_AUTHOR_EMAIL": "releases@example.com",
             "GIT_COMMITTER_NAME": "Harness Maxxing", "GIT_COMMITTER_EMAIL": "releases@example.com"}
    commit = _g(opt, "commit-tree", tree, "-p", parent, "-m", "Harness Maxxing archive", env=ident)
    _g(opt, "update-ref", ref, commit)
    return commit


def _old_code_installs_archive(opt: Path, work: Path) -> None:
    """The old `maxxing update`: fetch the archive, rebase the customizations onto it."""
    _old_code_fetches_archive(opt, work)
    _git("-c", "user.name=t", "-c", "user.email=t@t", "rebase", "-q", "origin/main", cwd=opt)


def _g(opt, *args, env=None):
    import os
    return subprocess.run(["git", "-C", str(opt), *args], capture_output=True, text=True,
                          env={**os.environ, **(env or {})}).stdout.strip()


def _licensed_with_custom(code, tmp_path, monkeypatch):
    work = code["work"]
    opt = _licensed_install(tmp_path, work)
    monkeypatch.setattr(config, "CODE", opt)
    monkeypatch.setattr(license, "GIT_URL", str(code["origin"]))
    from maxxing import cmd_core as _cc
    monkeypatch.setattr(_cc, "signature_mode", lambda branch: "off")    # this fake GitHub publishes unsigned versions
    config.set_secret(license.TOKEN, "a1.tok")
    config.set_secret("license_key", "HM-ABCD-EFGH-JKMN-PQRS")      # an old key, as an older version stored it
    (opt / "server" / "maxxing" / "rules.py").write_text("LIMIT = 50\nNAME = 'product'\n")
    assert run_cli("custom", "save", "Raise the limit to 50", "--why", "many sessions") == 0
    return opt


# ---- what is gone ----------------------------------------------------------------------------------------------
def test_the_archive_commands_are_gone(mx, capsys):
    for act in ("check", "ping"):
        with pytest.raises(SystemExit):
            run_cli("license", act)
    with pytest.raises(SystemExit):
        run_cli("update", "--allow-downgrade")
    for name in ("fetch_latest", "check", "ping", "download", "import_release", "verify_signature", "PUBKEYS",
                 "activate", "remove_key", "release", "machine_id", "KEY", "SEAT"):
        assert not hasattr(license, name), name
    for act in ("status", "activate", "remove", "release"):                 # the key command is gone too
        with pytest.raises(SystemExit):
            run_cli("license", act)


def test_the_key_page_is_gone(mx, client):
    assert client.get("/api/settings/license").status_code in (404, 405)
    assert client.put("/api/settings/license", json={"key": "HM-ABCD-EFGH-JKMN-PQRS"}).status_code in (404, 405)
    assert client.delete("/api/settings/license").status_code in (404, 405)


# ---- installs from before 2.0.0a87 move to the git repository --------------------------------------------------
def test_an_old_server_that_installs_this_version_from_an_archive_ends_on_stable(code, tmp_path, monkeypatch, capsys):
    """The 6 servers still on archives: their OLD code downloads the newest archive (a version with this code) and
    restarts; this code then moves the server to git by itself at start (no command), customizations kept."""
    from maxxing import auto_update, customs, smartupdate
    from maxxing.api import system
    work = code["work"]
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)       # an old version, customized
    _upstream_release(work, "1.1.0", extra="NEW.md")               # the version with this code...
    _git("push", "-q", "origin", "HEAD:stable", cwd=work)          # ...published: on `stable` and as an archive
    _old_code_installs_archive(opt, work)                          # what the old `maxxing update` does
    assert license.enabled() and _g(opt, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    # the new code starts (systemd restart by the old update): the start trigger, without its waits
    monkeypatch.setenv("MAXXING_AFTER_UPDATE_DELAY", "0")
    monkeypatch.setattr(system, "MOVE_QUIET_S", 0.0)
    monkeypatch.setattr(system, "_STARTED", 0.0)
    monkeypatch.setattr(auto_update, "_update_running", lambda: False)
    monkeypatch.setattr(smartupdate, "after_update", lambda: None)
    asyncio.run(system._after_update())
    assert not license.enabled(), config.load_config().get("license")
    assert _g(opt, "rev-parse", "--abbrev-ref", "HEAD") == "stable"
    assert _g(opt, "rev-parse", "--abbrev-ref", "stable@{upstream}") == "origin/stable"
    assert _g(opt, "rev-parse", "HEAD~1") == _g(work, "rev-parse", "HEAD")   # 1.1.0 of GitHub + the customization
    assert (opt / "NEW.md").exists() and "LIMIT = 50" in (opt / "server" / "maxxing" / "rules.py").read_text()
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit to 50"]
    assert not config.get_secret("license_key") and not config.get_secret("license_seat")   # the old key is forgotten
    # from now on a plain git update
    _upstream_release(work, "1.2.0")
    _git("push", "-q", "origin", "HEAD:stable", cwd=work)
    capsys.readouterr()
    assert run_cli("update") == 0, capsys.readouterr().out
    assert (opt / "server" / "maxxing" / "__init__.py").read_text().strip() == '__version__ = "1.2.0"'
    assert "LIMIT = 50" in (opt / "server" / "maxxing" / "rules.py").read_text()


def test_a_licensed_install_moves_to_git_and_keeps_its_customizations(code, tmp_path, monkeypatch, capsys):
    from maxxing import cmd_core, customs
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)
    work = code["work"]
    _git("push", "-q", "origin", "HEAD:stable", cwd=work)            # 1.0.0 is on GitHub `stable`
    head_before = _g(opt, "rev-parse", "HEAD")
    r = license.move_to_git()
    assert r["ok"] and r["moved"] and r["version"] == "1.0.0", r
    assert r["commit"] == _g(work, "rev-parse", "HEAD")             # same files -> that very commit
    assert _g(opt, "rev-parse", "--abbrev-ref", "HEAD") == "stable"
    assert _g(opt, "remote", "get-url", "origin") == str(code["origin"])
    assert _g(opt, "rev-parse", license.PRE_GIT_REF) == head_before
    assert not _g(opt, "branch", "--list", "main") and not _g(opt, "rev-parse", "-q", "--verify", "refs/remotes/origin/main")
    assert [c["title"] for c in customs.list_customs()] == ["Raise the limit to 50"]
    assert not license.enabled() and cmd_core.update_source() == "git"


def test_the_move_waits_until_the_version_is_on_stable(code, tmp_path, monkeypatch, capsys):
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)
    work = code["work"]
    _git("push", "-q", "origin", "HEAD:stable", cwd=work)
    _upstream_release(work, "1.1.0")                                 # only 1.1.0 published as an archive...
    _old_code_installs_archive(opt, work)                            # ...stable still at 1.0.0
    before = _g(opt, "rev-parse", "HEAD")
    r = license.try_move_to_git()
    assert not r["ok"] and "1.1.0 is not on stable" in r["error"]
    assert _g(opt, "rev-parse", "--abbrev-ref", "HEAD") == "main" and _g(opt, "rev-parse", "HEAD") == before
    assert license.enabled() and (config.load_config()["license"]["move_error"])
    assert not license.move_due()                                    # tried again in a few hours
    # `maxxing update` says why and changes nothing (no archive download in this code)
    capsys.readouterr()
    assert run_cli("update") == 1
    assert "1.1.0 is not on stable" in capsys.readouterr().out and _g(opt, "rev-parse", "HEAD") == before
    from maxxing import cmd_core
    chk = cmd_core.check_update()
    assert chk["ok"] is False and "not moved to the public git repository yet" in chk["error"]
    _git("push", "-q", "origin", "HEAD:stable", cwd=work)            # published on stable: it moves
    assert run_cli("update") == 0 and _g(opt, "rev-parse", "--abbrev-ref", "HEAD") == "stable"


def test_the_move_matches_the_version_when_the_files_differ(code, tmp_path, monkeypatch):
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)
    work = code["work"]
    (work / "ONLY-IN-GIT.md").write_text("x\n")                      # same version, not the same files
    _git("add", "-A", cwd=work)
    _git("commit", "-q", "--amend", "-m", "rules + docs", cwd=work)  # no commit of stable has the archive's files
    _git("push", "-q", "origin", "HEAD:stable", cwd=work)
    r = license.move_to_git()
    assert r["moved"] and r["commit"] == _g(work, "rev-parse", "HEAD")
    assert (opt / "ONLY-IN-GIT.md").exists() and "LIMIT = 50" in (opt / "server" / "maxxing" / "rules.py").read_text()


def test_the_move_never_touches_uncommitted_changes(code, tmp_path, monkeypatch):
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)
    _git("push", "-q", "origin", "HEAD:stable", cwd=code["work"])
    (opt / "server" / "maxxing" / "rules.py").write_text("LIMIT = 70\n")
    r = license.move_to_git()
    assert not r["ok"] and "uncommitted" in r["error"] and license.enabled()
    assert (opt / "server" / "maxxing" / "rules.py").read_text() == "LIMIT = 70\n"


def test_update_saves_uncommitted_changes_then_moves(code, tmp_path, monkeypatch, capsys):
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)
    _git("push", "-q", "origin", "HEAD:stable", cwd=code["work"])
    (opt / "server" / "maxxing" / "rules.py").write_text("LIMIT = 70\n")
    capsys.readouterr()
    assert run_cli("update") == 0
    out = capsys.readouterr().out
    assert "saved as customization" in out and "now updates from" in out
    assert _g(opt, "rev-parse", "--abbrev-ref", "HEAD") == "stable"
    assert (opt / "server" / "maxxing" / "rules.py").read_text() == "LIMIT = 70\n"


def test_update_moves_a_licensed_install_first(code, tmp_path, monkeypatch, capsys):
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)
    _git("push", "-q", "origin", "HEAD:stable", cwd=code["work"])
    capsys.readouterr()
    assert run_cli("update") == 0
    out = capsys.readouterr().out
    assert "now updates from" in out and _g(opt, "rev-parse", "--abbrev-ref", "HEAD") == "stable"


def test_the_move_starts_from_the_installed_version_not_a_fetched_one(code, tmp_path, monkeypatch):
    opt = _licensed_with_custom(code, tmp_path, monkeypatch)
    work = code["work"]
    v100 = _g(work, "rev-parse", "HEAD")
    _upstream_release(work, "1.1.0")
    _old_code_fetches_archive(opt, work)                           # fetched by the old daily check, never installed
    _git("push", "-q", "origin", "HEAD:stable", cwd=work)
    r = license.move_to_git()
    assert r["moved"] and r["version"] == "1.0.0" and r["commit"] == v100
    assert (opt / "server" / "maxxing" / "__init__.py").read_text().strip() == '__version__ = "1.0.0"'
    assert "LIMIT = 50" in (opt / "server" / "maxxing" / "rules.py").read_text()


def test_a_moved_install_forgets_its_old_key(code, tmp_path, monkeypatch):
    _licensed_with_custom(code, tmp_path, monkeypatch)
    _git("push", "-q", "origin", "HEAD:stable", cwd=code["work"])
    assert license.move_to_git()["moved"]
    assert not license.enabled() and not config.get_secret(license.TOKEN)
    assert not config.get_secret("license_key") and not config.get_secret("license_seat")


def test_an_install_already_on_git_forgets_a_former_key_and_nothing_else(mx):
    """A git install that once activated an Enterprise key: its key, seat and details go at the next start; the
    other secrets and settings stay, and an install still on archives keeps its token until it moves."""
    config.set_secrets({"license_key": "HM-ABCD-EFGH-JKMN-PQRS", "license_seat": "seat-tok", "OTHER": "keep-me",
                        license.TOKEN: "arch-tok"})
    config.update_config(license={"email": "boss@example.com", "activation_id": "a1", "move_error": "later"},
                         default_model="sonnet")
    assert license.forget_old_key() is True
    s = config.load_secrets()
    assert "license_key" not in s and "license_seat" not in s
    assert s["OTHER"] == "keep-me" and s[license.TOKEN] == "arch-tok"
    cfg = config.load_config()
    assert cfg["license"] == {"move_error": "later"} and cfg["default_model"] == "sonnet"
    assert license.forget_old_key() is False                          # nothing left: nothing written
    license._save_info(move_tried_at=1.0, email="x@example.com")      # never a field outside the move's
    assert config.load_config()["license"] == {"move_error": "later", "move_tried_at": 1.0}


def test_the_status_shows_only_the_move(mx, client):
    """The details of a former key (email, kind, dates) an older version stored are never shown; odd numbers
    (inf, nan, 10 ** 400) stay readable."""
    config.set_secret("license_key", "HM-ABCD-EFGH-JKMN-PQRS")
    config.update_config(license={"email": "boss@example.com", "kind": "paid", "max_servers": float("inf"),
                                  "moved_to_git": float("nan"), "move_error": "later", "move_tried_at": 10 ** 400})
    st = license.status()
    assert set(st) == {"enabled", "moved_to_git", "move_error", "move_tried_at"}
    assert st["moved_to_git"] is st["move_tried_at"] is None and st["move_error"] == "later"
    r = client.get("/api/system/version")
    assert r.status_code == 200, r.text
    assert set(r.json()["license"]) == {"enabled", "moved_to_git", "move_error"}


@pytest.mark.parametrize("section", ["x", [], 3])
def test_a_damaged_license_section_keeps_the_status_and_the_doctor(mx, section):
    from maxxing import cmd_core
    config.update_config(license=section)
    assert license.status()["enabled"] is False
    assert cmd_core.check_license()["level"] == cmd_core.INFO


class _Endless:
    """A cloud answer that never ends: counts the bytes handed out."""
    def __init__(self):
        self.sent = 0

    def read(self, n=-1):
        n = 8 << 20 if n is None or n < 0 else n              # "everything": stands for hundreds of MB
        self.sent += n
        return b" " * n

    def read1(self, n=-1):
        return self.read(min(n, 1 << 16) if n and n > 0 else 1 << 16)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_a_huge_answer_from_the_license_server_is_not_read_whole(monkeypatch):
    from maxxing import register
    answer = _Endless()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: answer)
    assert register._call("POST", "/v1/feedback", {}) == {"ok": False, "error": "bad_answer"}
    assert answer.sent <= license.ANSWER_MAX + (1 << 16)


class _Drip(_Endless):
    """A cloud answer sent one byte at a time, slowly."""
    def read1(self, n=-1):
        time.sleep(0.05)
        self.sent += 1
        return b" "

    def read(self, n=-1):                                 # a full read waits for every byte: cut at 4 s here
        time.sleep(4)
        return b" "


def test_an_answer_sent_drop_by_drop_ends_on_a_deadline(monkeypatch):
    """urlopen's timeout counts per socket read: one byte every 20 s kept a call (and a thread) forever."""
    from maxxing import register
    monkeypatch.setattr(license, "ANSWER_DEADLINE", 0.3)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Drip())
    t = time.monotonic()
    with pytest.raises(TimeoutError):                    # offline for the callers, as a socket timeout
        register._call("POST", "/v1/feedback", {})
    assert time.monotonic() - t < 3


@pytest.mark.parametrize("bad", ["abc", [1], {"a": 1}, "nan", 1e999, 1e300])
def test_a_damaged_move_tried_at_does_not_break_the_move_check(mx, bad):
    config.update_config(license={"move_tried_at": bad})
    assert license.move_due() is True                                # as if never tried


def test_the_ping_loop_survives_a_failing_move_check(mx, monkeypatch):
    from maxxing import register
    from maxxing.api import system
    beats: list = []
    sleeps: list = []

    async def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) > 3:
            raise asyncio.CancelledError

    def boom():
        raise ValueError("bad move_tried_at")
    monkeypatch.setattr(system.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(license, "enabled", lambda: True)
    monkeypatch.setattr(license, "move_due", boom)
    monkeypatch.setattr(register, "heartbeat_due", lambda: True)
    monkeypatch.setattr(register, "heartbeat", lambda: beats.append(1))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(system._ping_loop())
    assert len(beats) == 3                                           # one heartbeat per hour, the loop goes on
