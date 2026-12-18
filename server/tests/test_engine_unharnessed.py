"""Unharnessed: what is its own (its provider and model by flags and environment, its agent folder, its instructions file
without the folder's own CLAUDE.md, its one tool, the context size it says, its install). What every engine must do is
in tests/test_engine_conformance.py."""
from __future__ import annotations

import hashlib
import io
import tarfile

from maxxing.engines import contract, unharnessed
from test_engines_acp_more import _kept, _run


def _go(mx, text, **kw):
    return _run(mx, "unharnessed", text, **kw)


def test_unharnessed_gets_its_provider_by_flags_and_environment_its_own_folder_and_global_instructions(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    (mx["ws"] / "extra.md").write_text("Imported: KIWI.\n")
    evs, call, p = _go(mx, "hello", system="Be brief.",
                       env={"ANTHROPIC_API_KEY": "sk-of-the-server", "UNHARNESSED_FAUX_SCRIPT": "x"})
    assert evs and evs[-1]["ok"], (evs, p.stderr)
    assert call["argv"] == ["--mode", "acp", "--offline", "--provider", "openrouter", "--model", "qwen/qwen3-coder-next"]
    assert not call["loaded"]
    env = call["env"]
    assert env["OPENROUTER_API_KEY"] == "sk-or-turn" and "ANTHROPIC_API_KEY" not in env     # the turn's key only
    assert "UNHARNESSED_FAUX_SCRIPT" not in env and env["DO_NOT_TRACK"] == "1"
    assert call["home"] == str(mx["state"] / "engines" / "unharnessed" / "homes" / "t-1") == env["UNHARNESSED_CODING_AGENT_DIR"]
    assert env["UNHARNESSED_KERNEL_VENV"] == str(mx["state"] / "engines" / "unharnessed" / "kernel-venv")
    assert "Be brief." in call["instructions"]
    assert "MANGO" not in call["instructions"]        # it reads the CLAUDE.md of the folder by itself: not twice
    assert "sk-or-turn" not in _kept(call) and "sk-of-the-server" not in _kept(call)       # the key is never written
    res = evs[-1]
    assert res["cost_kind"] == "none" and res["usage"]["input"] > 0          # the context it ended with, no dollars


def test_unharnessed_one_tool_is_a_python_cell_resumes_and_says_a_lost_session(mx):
    evs, call, _ = _go(mx, "SHELL: echo hi", thread="t-a")
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"]) == ("Python cell", "shell") and "echo hi" in use["input"]["command"]
    assert not call["asked"]
    evs, call, _ = _go(mx, "again", thread="t-a", fresh=False)
    assert call["loaded"] and [e["text"] for e in evs if e["type"] == "assistant"] == ["Fake unharnessed answer to: again"]
    (mx["tmp"] / "fake-unharnessed" / "forget").write_text("")
    evs, _, p = _go(mx, "again", thread="t-a", fresh=False)
    assert p.returncode == 1 and "thread lost" in p.stderr and not evs


def test_a_model_of_another_provider_is_given_no_flags_and_a_short_call_leaves_nothing(mx):
    assert unharnessed.flags("gemini/gemini-3.8-flash") == ["--provider", "google", "--model", "gemini-3.8-flash"]
    assert unharnessed.flags("nowhere/x") == [] and unharnessed.flags("openrouter") == []
    evs, call, _ = _go(mx, "title", ephemeral=True, only_kinds=[], instructions="Title only.")
    assert call["instructions"] == "Title only."


def test_unharnessed_provider_error_reaches_the_result(mx):
    evs, _, p = _go(mx, "FAIL now", thread="t-3")
    assert not evs[-1]["ok"] and evs[-1]["stop_reason"] == "error" and p.returncode == 1


def test_unharnessed_is_listed_with_honest_capabilities():
    from maxxing import engines
    assert "unharnessed" not in " ".join(engines.problems())
    caps = engines.caps("unharnessed")
    assert caps["status"] == "beta" and caps["cost"] == "none" and caps["models"] == "provider"
    assert {k for k, _ in unharnessed.TOOLS.values()} <= set(contract.TOOL_KINDS)
    assert set(unharnessed.PROVIDERS) == set(unharnessed.PROVIDER_NAMES)
    assert unharnessed.DEFAULT_MODEL.partition("/")[0] in unharnessed.PROVIDERS


def _archive(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in files.items():
            i = tarfile.TarInfo(name)
            i.size = len(data)
            t.addfile(i, io.BytesIO(data))
    return buf.getvalue()


def _fake_download(monkeypatch, data: bytes):
    import urllib.request
    monkeypatch.delenv("MAXXING_UNHARNESSED_BIN", raising=False)
    monkeypatch.setattr(unharnessed.helper, "machine", lambda: ("linux", "x64"))
    monkeypatch.setattr(unharnessed, "_uv", lambda: "/x/uv")
    monkeypatch.setitem(unharnessed.BUILDS, ("linux", "x64"), ("http://x/u.tgz", hashlib.sha256(data).hexdigest()))
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=0: io.BytesIO(data))


def test_install_downloads_the_pinned_archive_checks_it_and_builds_the_kernel(mx, monkeypatch):
    data = _archive({"unharnessed/unharnessed": b"#!/bin/sh\n", "unharnessed/unharnessed-runtime/k.py": b"x"})
    _fake_download(monkeypatch, data)
    built = []
    monkeypatch.setattr(unharnessed, "_bootstrap", lambda b, uv: built.append((b, uv)) or (True, ""))
    assert unharnessed.install() == (True, unharnessed.PIN)
    exe = unharnessed.home() / unharnessed.BIN_PATH
    assert exe.is_file() and exe.stat().st_mode & 0o111 and built == [(str(exe), "/x/uv")]
    assert (exe.parent / "unharnessed-runtime" / "k.py").is_file() and unharnessed.binary() == str(exe)
    assert unharnessed.install("0.0.1")[0] is False                        # only the tested version


def test_install_refuses_a_bad_checksum_an_unsafe_archive_and_keeps_the_working_one_when_the_kernel_fails(mx, monkeypatch):
    good = _archive({"unharnessed/unharnessed": b"#!/bin/sh\n"})
    _fake_download(monkeypatch, good)
    monkeypatch.setitem(unharnessed.BUILDS, ("linux", "x64"), ("http://x/u.tgz", "0" * 64))
    ok, why = unharnessed.install()
    assert not ok and "checksum" in why and not (unharnessed.home() / "pkg").exists()
    evil = _archive({"../escape": b"x", "unharnessed/unharnessed": b"x"})
    _fake_download(monkeypatch, evil)
    ok, why = unharnessed.install()
    assert not ok and "unexpected entry" in why and not (unharnessed.home() / "escape").exists()
    assert not (unharnessed.home() / "pkg.new").exists()                   # nothing left behind
    link = io.BytesIO()
    with tarfile.open(fileobj=link, mode="w:gz") as t:
        i = tarfile.TarInfo("unharnessed/unharnessed")
        i.type, i.linkname = tarfile.SYMTYPE, "/etc/passwd"
        t.addfile(i)
    _fake_download(monkeypatch, link.getvalue())
    ok, why = unharnessed.install()
    assert not ok and "unexpected entry" in why
    exe = unharnessed.home() / unharnessed.BIN_PATH
    exe.parent.mkdir(parents=True)
    exe.write_text("working")
    _fake_download(monkeypatch, good)
    monkeypatch.setattr(unharnessed, "_bootstrap", lambda b, uv: (False, "no network for uv"))
    assert unharnessed.install() == (False, "no network for uv")
    assert exe.read_text() == "working" and not (unharnessed.home() / "pkg.old").exists()
    _fake_download(monkeypatch, good)
    real = unharnessed.os.replace                                  # the second rename fails: the first is undone
    monkeypatch.setattr(unharnessed, "_bootstrap", lambda b, uv: (True, ""))
    monkeypatch.setattr(unharnessed.os, "replace",
                        lambda a, b: (_ for _ in ()).throw(OSError("disk full")) if str(a).endswith("pkg.new") else real(a, b))
    ok, why = unharnessed.install()
    assert not ok and "disk full" in why and exe.read_text() == "working"


def test_install_says_what_is_missing(mx, monkeypatch):
    _fake_download(monkeypatch, b"")
    monkeypatch.setattr(unharnessed, "_uv", lambda: None)
    ok, why = unharnessed.install()
    assert not ok and "uv" in why
    monkeypatch.setattr(unharnessed.helper, "machine", lambda: ("win32", "x64"))
    ok, why = unharnessed.install()
    assert not ok and "platform" in why
