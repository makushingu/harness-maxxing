"""External components (deps.toml, deps.py, `maxxing deps`, install.sh's `dep` / `fetch_verified`): the manifest is
complete and read the same way by both, downloads are checked before use, updates go side by side and keep the old
version when the new one fails, verify finds files another user could replace, clean / remove / uninstall leave
nothing behind, the weekly jobs exist. Nothing here touches the real system (conftest: _never_the_real_tools)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import tomllib
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from maxxing import cli, cmd_core, config, deps

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "install.sh"


def sh(snippet: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'MAXXING_INSTALL_LIB=1 source "{INSTALL}"; set +e; {snippet}'],
                          capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin", **env})


@pytest.fixture
def st(tmp_path, monkeypatch):
    state = tmp_path / "state"
    (state / "tools").mkdir(parents=True)
    monkeypatch.setattr(config, "STATE", state)
    monkeypatch.setenv("MAXXING_STATE", str(state))
    deps.LINK_DIR.mkdir(parents=True, exist_ok=True)
    (tmp_path / "sysbin").mkdir()
    monkeypatch.setattr(deps, "SYSTEM_PATH", (str(deps.LINK_DIR), str(tmp_path / "sysbin")))   # no Node of the box
    return state


# ---- the manifest ----------------------------------------------------------------------------------------------
def test_manifest_pins_every_download_for_both_machines():
    comps = deps.load()
    assert {"uv", "python", "node", "claude", "caddy", "scrapling", "chromium", "remotion", "whisper", "garage"} <= set(comps)
    for name, c in comps.items():
        assert c.get("title") and c.get("path") and c.get("update") in ("auto", "self", "apt", "manual"), name
        assert c.get("remove"), name
        if "url" in c and name != "garage":
            assert c["url"].startswith("https://"), name
            for m in c.get("machines") or ("x86_64", "aarch64"):    # signal-cli: no aarch64 build is published
                assert re.fullmatch(r"[0-9a-f]{64}", deps.sha_of(c, m)), (name, m)
                assert deps.url_of(c, m).startswith("https://") and "{" not in deps.url_of(c, m)
        if "lock" in c:
            assert deps.lock_path(c).is_file(), name
    assert re.fullmatch(r"[0-9A-F]{40}", comps["caddy"]["key_fingerprint"])
    assert all(re.fullmatch(r"[0-9a-f]{40}", r) for r in comps["whisper"]["revisions"].values())


def test_scrapling_lock_pins_every_package_with_a_hash():
    c = deps.get("scrapling")
    text = deps.lock_path(c).read_text()
    pins = deps.requirement_pins(deps.lock_path(c))
    assert ("scrapling", c["version"]) in pins and len(pins) > 10
    for block in re.split(r"\n(?=[A-Za-z0-9])", text.split("\n", 2)[2]):
        assert "--hash=sha256:" in block, block[:60]


def test_no_download_is_piped_into_a_shell_anywhere():
    """The dev's remark: no `curl | sh` of a third-party script, in the installer, scripts, server code or skills."""
    pat = re.compile(r"(curl|wget)[^\n|]*\|\s*(sudo\s+)?(\S+=\S+\s+)*(ba)?sh\b")
    files = [INSTALL, *ROOT.joinpath("scripts").glob("*.sh"), *ROOT.joinpath("server/maxxing").rglob("*.py"),
             *ROOT.joinpath("skills").rglob("*.md"), *ROOT.joinpath("templates").rglob("*.md")]
    bad = []
    for f in files:
        for i, ln in enumerate(f.read_text(errors="ignore").splitlines(), 1):
            if (pat.search(ln) and "get.harness-maxxing.com" not in ln      # our own signed installer
                    and "/api/devices/install/" not in ln):                  # Harness Link, from the person's own server
                bad.append(f"{f.relative_to(ROOT)}:{i}: {ln.strip()[:80]}")
    assert not bad, bad
    text = INSTALL.read_text()
    assert "claude.ai/install.sh" not in text and "astral.sh/uv/install" not in text
    assert not re.search(r"^(UV|NODE)_(VERSION|SHA256)", text, re.M)    # pins live in deps.toml only


def test_node_pin_satisfies_every_lockfile_floor():
    """F15: the lockfiles ask for Node.js >= 22.22.0 (react-router); a major-only check accepted 20.x."""
    floor = deps.node_required()
    assert floor >= (22, 22, 0)
    assert deps.vtuple(deps.get("node")["version"]) >= floor


# ---- fetch_verified --------------------------------------------------------------------------------------------
def test_server_fetch_verified_refuses_plain_http_and_bad_checksums(tmp_path, monkeypatch):
    with pytest.raises(deps.DepError, match="not HTTPS"):
        deps.fetch_verified("http://example.com/x", "0" * 64, tmp_path / "x")

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=60: Resp(b"payload"))
    with pytest.raises(deps.DepError, match="checksum mismatch"):
        deps.fetch_verified("https://example.com/x", "0" * 64, tmp_path / "x")
    assert not (tmp_path / "x").exists() and not (tmp_path / "x.part").exists()
    out = deps.fetch_verified("https://example.com/x", hashlib.sha256(b"payload").hexdigest(), tmp_path / "x")
    assert out.read_bytes() == b"payload"


def test_work_dir_is_private_under_the_state_and_removed(st):
    with deps.work_dir() as w:
        assert w.is_relative_to(st / "tmp") and (os.stat(st / "tmp").st_mode & 0o777) == 0o700
        (w / "f").write_text("x")
    assert not w.exists()


# ---- node: side by side, switch, rollback, legacy cleanup -------------------------------------------------------
def _node_tarball(version: str, broken: bool = False) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tf:
        script = b"#!/bin/sh\necho v" + version.encode() + b"\n" if not broken else b"#!/bin/sh\nexit 3\n"
        for name, data, mode in ((f"node-v{version}/bin/node", script, 0o755),
                                 (f"node-v{version}/bin/npm", b"#!/bin/sh\n", 0o755),
                                 (f"node-v{version}/lib/node_modules/npm/x.js", b"", 0o644)):
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode, ti.uid, ti.gid = len(data), mode, 1000, 1000      # like nodejs.org's tarballs
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _fake_fetch(payload: bytes):
    def fetch(url, sha, dest, timeout=600):
        dest.write_bytes(payload)
        return dest
    return fetch


def test_node_update_side_by_side_links_and_legacy(st, monkeypatch, tmp_path):
    c = deps.get("node")
    v = c["version"]
    legacy = tmp_path / "usrlocal"                     # Node.js an older installer extracted into "/usr/local"
    (legacy / "bin").mkdir(parents=True)
    (legacy / "bin" / "node").write_text("old")
    (legacy / "lib/node_modules/npm").mkdir(parents=True)
    (st / "install-manifest").write_text(f"node {legacy}\nufw enabled\n")
    monkeypatch.setattr(deps, "LINK_DIR", legacy / "bin")
    monkeypatch.setattr(deps, "fetch_verified", _fake_fetch(_node_tarball(v)))
    monkeypatch.setattr(deps, "node_required", lambda: (0, 0, 0))
    res, text = deps._up_node(c)
    assert res in ("installed", "updated"), text
    final = st / "tools" / "nodejs" / v
    assert (st / "tools/nodejs/current").resolve() == final.resolve()
    assert all(p.lstat().st_uid == os.getuid() for p in final.rglob("*"))    # never the tarball's uid 1000
    link = legacy / "bin" / "node"
    assert link.is_symlink() and os.readlink(link).endswith("nodejs/current/bin/node")
    assert not (legacy / "lib/node_modules/npm").exists()
    assert (st / "install-manifest").read_text() == "ufw enabled\n"
    assert deps.installed("node")["version"] == v and deps._up_node(c)[0] == "ok"


def test_node_update_that_does_not_run_keeps_the_old_one(st, monkeypatch):
    c = deps.get("node")
    old = st / "tools/nodejs/20.0.0"
    (old / "bin").mkdir(parents=True)
    (old / "bin" / "node").write_text("#!/bin/sh\necho v20.0.0\n")
    deps._symlink(old, st / "tools/nodejs/current")
    monkeypatch.setattr(deps, "fetch_verified", _fake_fetch(_node_tarball(c["version"], broken=True)))
    with pytest.raises(deps.DepError, match="does not run"):
        deps._up_node(c)
    assert (st / "tools/nodejs/current").resolve() == old.resolve()
    assert not list((st / "tools/nodejs").glob(".*.new"))


@pytest.mark.skipif(os.geteuid() != 0, reason="verify expects root-owned files")
def test_uv_update_checks_the_new_binary_and_records_it(st, monkeypatch):
    c = deps.get("uv")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for n in ("uv", "uvx"):
            data = f"#!/bin/sh\necho 'uv {c['version']} (test)'\n".encode()
            ti = tarfile.TarInfo(f"uv-x/{n}"); ti.size, ti.mode = len(data), 0o755
            tf.addfile(ti, io.BytesIO(data))
    monkeypatch.setattr(deps, "fetch_verified", _fake_fetch(buf.getvalue()))
    assert deps._up_uv(c)[0] in ("installed", "updated")
    assert deps.installed("uv")["version"] == c["version"]
    assert [r["level"] for r in deps.verify(["uv"])] == ["ok"]
    (deps.LINK_DIR / "uv").write_text("#!/bin/sh\necho 'uv 0.13.1'\n# swapped\n")
    assert "changed since it was installed" in deps.verify(["uv"])[0]["text"]


# ---- verify: owners --------------------------------------------------------------------------------------------
@pytest.mark.skipif(os.geteuid() != 0, reason="chown needs root")
def test_verify_finds_files_another_user_could_replace(st):
    d = st / "tools/nodejs/22.0.0/bin"
    d.mkdir(parents=True)
    (d / "node").write_text("#!/bin/sh\necho v22.0.0\n")
    (d / "node").chmod(0o755)
    deps._symlink(d.parent, st / "tools/nodejs/current")
    assert deps.verify(["node"])[0]["level"] == "ok"
    try:
        os.chown(d / "node", 1000, 1000)
    except PermissionError:                          # root without CAP_CHOWN (a sandbox)
        pytest.skip("chown not permitted here")
    r = deps.verify(["node"])[0]
    assert r["level"] == "fail" and "not owned by root" in r["text"]
    os.chown(d / "node", 0, 0)
    (d / "node").chmod(0o777)
    assert deps.verify(["node"])[0]["level"] == "fail"
    assert cmd_core.check_managed_deps()["level"] == cmd_core.FAIL


# ---- remove, clean ---------------------------------------------------------------------------------------------
@pytest.mark.skipif(os.geteuid() != 0, reason="maxxing deps runs as root")
def test_remove_lists_and_refuses_essentials(st, capsys):
    rem = st / "tools/remotion/node_modules"
    rem.mkdir(parents=True)
    with pytest.raises(deps.DepError, match="needed by Harness Maxxing"):
        deps.remove("python")
    assert cli.main(["deps", "remove", "remotion"]) == 0
    assert not (st / "tools/remotion").exists()
    assert cli.main(["deps", "remove", "uv"]) == 1 and "needed" in capsys.readouterr().err


def test_drop_other_libc_keeps_only_this_hosts_native_builds(tmp_path):
    nm = tmp_path / "node_modules"
    pkgs = {"@rspack/binding-linux-x64-gnu": ["glibc"], "@rspack/binding-linux-x64-musl": ["musl"],
            "@rspack/core": None, "compositor-musl": ["musl"], "any-libc": []}
    for name, libc in pkgs.items():
        (nm / name).mkdir(parents=True)
        (nm / name / "package.json").write_text(json.dumps({"name": name, **({"libc": libc} if libc is not None else {})}))
    (nm / "broken").mkdir()
    (nm / "broken/package.json").write_text("{")
    assert deps.drop_other_libc(nm, "musl") == [] and deps.drop_other_libc(nm, "") == []
    assert deps.drop_other_libc(nm, "glibc") == ["@rspack/binding-linux-x64-musl", "compositor-musl"]
    left = {p.parent.relative_to(nm).as_posix() for p in nm.glob("**/package.json")}
    assert left == {"@rspack/binding-linux-x64-gnu", "@rspack/core", "any-libc", "broken"}


def test_drop_other_libc_never_deletes_through_a_link(tmp_path):
    mods = tmp_path / "node_modules"
    mods.mkdir()
    for name in ("scope/pkg", "linked"):
        d = tmp_path / "outside" / name
        d.mkdir(parents=True)
        (d / "package.json").write_text(json.dumps({"libc": ["musl"]}))
    (mods / "@evil").symlink_to(tmp_path / "outside" / "scope")
    (mods / "linked").symlink_to(tmp_path / "outside" / "linked")
    assert deps.drop_other_libc(mods, libc="glibc") == []
    assert (tmp_path / "outside" / "scope" / "pkg" / "package.json").exists()
    assert (tmp_path / "outside" / "linked" / "package.json").exists()


def test_drop_other_libc_follows_npm_negations_and_skips_non_objects(tmp_path):
    nm = tmp_path / "node_modules"
    pkgs = {"not-musl": {"libc": ["!musl"]}, "not-glibc": {"libc": ["!glibc"]}, "a-list": ["x"]}
    for name, data in pkgs.items():
        (nm / name).mkdir(parents=True)
        (nm / name / "package.json").write_text(json.dumps(data))
    assert deps.drop_other_libc(nm, "glibc") == ["not-glibc"]
    assert {p.parent.name for p in nm.glob("*/package.json")} == {"not-musl", "a-list"}


def test_clean_drops_old_versions_orphans_caches_and_big_logs(st, monkeypatch):
    home = deps.root_home()
    (home / ".cache/uv/x").mkdir(parents=True)
    (home / ".cache/uv/x/blob").write_bytes(b"0" * 1000)
    (home / ".npm/_cacache").mkdir(parents=True)
    nd = st / "tools/nodejs"
    for v in ("22.1.0", "22.2.0"):
        (nd / v / "bin").mkdir(parents=True)
    deps._symlink(nd / "22.2.0", nd / "current")
    br = st / "tools/browsers"
    for name in ("chromium-1200", "chromium-1243", "chromium_headless_shell-1243", "ffmpeg-1011"):
        (br / name).mkdir(parents=True)
    monkeypatch.setattr(deps, "playwright_revisions", lambda py=None: {"playwright": "1243"})
    (st / "tools/remotion.new").mkdir()
    (st / "tmp/old").mkdir(parents=True)
    os.utime(st / "tmp/old", (1, 1))
    (st / "logs").mkdir()
    (st / "logs/server.log").write_bytes(b"a" * (deps.LOG_MAX + 10))
    dry = deps.clean(dry=True)
    assert (nd / "22.1.0").exists() and dry
    assert (home / ".cache/uv").exists() and not any(Path(x["path"]).name == "uv" for x in deps.clean(dry=True))
    out = {Path(x["path"]).name for x in deps.clean(caches=True)}
    assert {"uv", "_cacache", "22.1.0", "chromium-1200", "chromium_headless_shell-1243", "remotion.new", "server.log", "old"} <= out
    assert (nd / "22.2.0").exists() and (br / "chromium-1243").exists() and (br / "ffmpeg-1011").exists()
    assert (st / "logs/server.log").stat().st_size == deps.LOG_KEEP


# ---- check (OSV) -----------------------------------------------------------------------------------------------
def test_check_notifies_once_per_advisory_set(mx, monkeypatch):
    from maxxing import depcheck, feed
    monkeypatch.setattr(depcheck, "osv_scan", lambda timeout=30: {"checked": 3, "vulnerable": []})
    monkeypatch.setattr(deps, "installed", lambda n: {"version": "0.13.1" if n == "uv" else None, "where": "",
                                                      "managed": True, "detail": ""})

    def post(url, body, timeout=30):
        return {"results": [{"vulns": [{"id": "GHSA-test"}]} if q["package"]["name"] == "uv" else {}
                            for q in body["queries"]]}
    monkeypatch.setattr(depcheck, "_post_json", post)
    r = deps.check()
    assert [v["name"] for v in r["vulnerable"]] == ["uv"] and r["checked"] > 3
    assert deps.notify_vulnerable(r) and not deps.notify_vulnerable(r)       # once per set of advisories
    evs = [e for e in feed.list_events()["events"] if "vulnerab" in e["title"]]
    assert len(evs) == 1 and "GHSA-test" in evs[0]["body"]
    assert evs[0]["url"] == "/settings/updates"                              # where updates are, not General


def test_default_jobs_include_weekly_clean_and_check():
    jobs = dict(cmd_core.default_jobs())
    assert jobs["deps-clean"]["command"].endswith("deps clean --quiet") and jobs["deps-clean"]["enabled"]
    assert jobs["deps-check"]["command"].endswith("deps check --notify") and jobs["deps-check"]["notify"] == "never"


# ---- CLI, doctor -----------------------------------------------------------------------------------------------
def test_cli_list_json_and_exit_code(st, capsys):
    rc = cli.main(["deps", "list", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rc == 0 and {r["name"] for r in rows} >= {"uv", "node", "chromium"}
    assert cli.main(["deps", "list"]) == 1                          # nothing installed in this state: missing


def test_verify_and_update_refuse_an_unknown_component(st, capsys):
    for action in ("verify", "update"):
        assert cli.main(["deps", action, "typo"]) == 1
        assert "unknown component" in capsys.readouterr().err
    assert cli.main(["deps", "update", "caddy"]) == 1
    assert "caddy is not updated" in capsys.readouterr().err


def test_python_m_maxxing_returns_the_exit_code(tmp_path):
    r = subprocess.run([os.sys.executable, "-m", "maxxing", "deps", "nope"], capture_output=True, text=True,
                       timeout=60, env={**os.environ, "MAXXING_STATE": str(tmp_path)})
    assert r.returncode == 2


# ---- tools paths: one Chromium ---------------------------------------------------------------------------------
def test_one_chromium_for_pdfs_and_remotion(st, monkeypatch):
    from maxxing import cmd_video
    exe = st / "tools/browsers/chromium-1243/chrome-linux64/chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setattr(deps, "playwright_revisions", lambda py=None: {"playwright": "1243"})
    assert cmd_video.browser() == exe
    cfg = (ROOT / "templates/remotion/remotion.config.js").read_text()
    assert "setBrowserExecutable" in cfg and "chrome-for-testing" in cfg


def test_chromium_on_arm64_is_found_and_counted_installed(st, monkeypatch):
    # patchright puts the arm64 build in chrome-linux-arm64/
    exe = st / "tools/browsers/chromium-1248/chrome-linux-arm64/chrome"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    (exe.parent.parent / "INSTALLATION_COMPLETE").write_text("")
    monkeypatch.setattr(deps, "playwright_revisions", lambda py=None: {"patchright": "1248"})
    assert deps.chromium_bin() == exe and deps.chromium_bin("1248") == exe
    from maxxing.browser import unit
    assert "chromium-*/chrome-linux*}/chrome" in unit.apparmor_profile(exe)


def test_chromium_download_error_keeps_the_start_of_the_output():
    out = "ERROR: the real cause\n" + "|" * 2000 + " 100%"
    msg = deps._clip(out)
    assert msg.startswith("ERROR: the real cause") and msg.endswith("100%") and len(msg) < 700


def test_chromium_update_fails_when_one_install_removed_the_other(st, monkeypatch, tmp_path):
    # playwright's install garbage-collects the revision patchright needs when they differ
    base = st / "tools/browsers"
    monkeypatch.setattr(deps, "scrapling_python", lambda: tmp_path / "python")
    monkeypatch.setattr(deps, "playwright_revisions", lambda py=None: {"patchright": "1248", "playwright": "1255"})

    def install(cmd, timeout=600, env=None, cwd=None):
        rev = "1248" if cmd[2] == "patchright" else "1255"
        for d in base.glob("chromium-*"):
            shutil.rmtree(d)
        exe = base / f"chromium-{rev}/chrome-linux64/chrome"
        exe.parent.mkdir(parents=True)
        exe.write_text("")
        (base / f"chromium-{rev}/INSTALLATION_COMPLETE").write_text("")
        return 0, ""
    monkeypatch.setattr(deps, "_run", install)
    monkeypatch.setattr(deps, "missing_libs", lambda b: [])
    with pytest.raises(deps.DepError, match="1248 was removed"):
        deps._up_chromium({})


def test_video_new_on_a_file_says_so(st, tmp_path):
    from maxxing import cmd_video
    (cmd_video.tools_dir() / "node_modules").mkdir(parents=True)
    f = tmp_path / "notes.txt"
    f.write_text("x")
    with pytest.raises(SystemExit) as e:
        cmd_video.new_project(f)
    assert "is a file, not a folder" in str(e.value)
    with pytest.raises(SystemExit) as e:
        cmd_video.new_project(f / "sub")
    assert "Cannot create the project" in str(e.value)


def test_pdf_timeout_raises_system_exit(st, monkeypatch, tmp_path):
    from maxxing import cmd_video
    monkeypatch.setattr(cmd_video, "browser", lambda: tmp_path / "chrome")
    monkeypatch.setattr(cmd_video, "_node", lambda: "node")

    def hung(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(cmd_video.subprocess, "run", hung)
    with pytest.raises(SystemExit) as e:
        cmd_video.pdf(str(tmp_path / "page.html"), tmp_path / "out.pdf")
    assert str(e.value).startswith("PDF failed:")


def test_session_path_has_the_managed_node(st, monkeypatch, tmp_path):
    from maxxing.sessions import spawn
    (st / "tools/nodejs/current/bin").mkdir(parents=True)
    if shutil.which("node", path="/usr/local/bin"):
        pytest.skip("this box has a Node.js in /usr/local/bin")
    monkeypatch.setenv("PATH", str(tmp_path / "sysbin"))             # a server without Node.js
    monkeypatch.setenv("HOME", str(tmp_path))
    assert str(st / "tools/nodejs/current/bin") in spawn.base_env()["PATH"].split(":")


def test_session_path_keeps_the_node_the_server_has(st, monkeypatch, tmp_path):
    """Adapted at integration: a turn administering the server uses the server's Node.js, not ours."""
    from maxxing.sessions import spawn
    (st / "tools/nodejs/current/bin").mkdir(parents=True)
    sysbin = tmp_path / "sysbin"
    (sysbin / "node").write_text("#!/bin/sh\n")
    (sysbin / "node").chmod(0o755)
    monkeypatch.setenv("PATH", str(sysbin))
    assert str(st / "tools/nodejs/current/bin") not in spawn.base_env()["PATH"].split(":")



def _fake_node(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "node").write_text("#!/bin/sh\n")
    (folder / "node").chmod(0o755)
    return folder / "node"


def test_pdf_node_prefers_the_managed_node_over_an_older_system_one(st, monkeypatch, tmp_path):
    """print_pdf.mjs needs Node.js 22 (global WebSocket): a server with an older system Node.js (Debian 12 ships 18)
    and the managed one installed prints with the managed one, not with the first `node` of the PATH."""
    from maxxing import cmd_video
    managed = _fake_node(st / "tools/nodejs/current/bin")
    monkeypatch.setenv("PATH", str(_fake_node(tmp_path / "sysbin").parent))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cmd_video._node() == str(managed)


def test_pdf_node_falls_back_to_the_system_node(st, monkeypatch, tmp_path):
    from maxxing import cmd_video
    if shutil.which("node", path="/usr/local/bin"):
        pytest.skip("this box has a Node.js in /usr/local/bin")
    system = _fake_node(tmp_path / "sysbin")
    monkeypatch.setenv("PATH", str(system.parent))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cmd_video._node() == str(system)

# ---- uninstall -------------------------------------------------------------------------------------------------
def test_uninstall_purge_removes_what_the_manifest_lists(st, tmp_path, monkeypatch):
    monkeypatch.setattr(cmd_core, "systemctl", lambda *a, timeout=60: (0, ""))
    calls = []
    monkeypatch.setattr(cmd_core, "run", lambda cmd, **kw: (calls.append(cmd), (0, ""))[1])
    for f in ("scrapling", "scrapling-python"):
        (deps.LINK_DIR / f).write_text("#!/bin/bash\n# Harness Maxxing wrapper: x\n")
    (deps.LINK_DIR / "rg").write_text("not ours")
    (st / "tools/nodejs/22.0.0/bin").mkdir(parents=True)
    deps._symlink(st / "tools/nodejs/22.0.0", st / "tools/nodejs/current")
    deps._symlink(st / "tools/nodejs/current/bin/node", deps.LINK_DIR / "node")
    (deps.LINK_DIR / "uv").write_text("uv")
    deps.write_record("uv", {"version": "x", "files": {}})
    cmd_core.F2B_JAIL.parent.mkdir(parents=True)
    cmd_core.F2B_JAIL.write_text("[sshd]\n")
    cmd_core.FSTAB.write_text("UUID=1 / ext4 defaults 0 1\n/swapfile none swap sw 0 0\n")
    (st / "install-manifest").write_text(f"swapfile {tmp_path / 'swapfile'}\n")
    (tmp_path / "swapfile").write_bytes(b"0")
    cmd_core.FSTAB.write_text(f"UUID=1 / ext4 defaults 0 1\n{tmp_path / 'swapfile'} none swap sw 0 0\n")
    cmd_core._uninstall_components((st / "install-manifest").read_text().splitlines(), purge=True)
    left = sorted(p.name for p in deps.LINK_DIR.iterdir())
    assert left == ["rg"], left
    assert not (st / "tools/nodejs").exists() and not cmd_core.F2B_JAIL.exists()
    assert cmd_core.FSTAB.read_text() == "UUID=1 / ext4 defaults 0 1\n" and not (tmp_path / "swapfile").exists()
    assert ["swapoff", str(tmp_path / "swapfile")] in calls


def test_python_update_finds_the_newest_managed_build(st, monkeypatch):
    root = st / "tools/python"
    for v in ("3.12.9", "3.12.15"):
        b = root / f"cpython-{v}-linux-x86_64-gnu/bin/python3.12"
        b.parent.mkdir(parents=True)
        b.write_text("")
    (deps.LINK_DIR / "uv").write_text("")
    monkeypatch.setattr(deps, "_run", lambda cmd, **kw: (0, ""))
    monkeypatch.setattr(deps, "installed", lambda n: {"version": "3.12", "where": "", "managed": False, "detail": ""})
    seen = []
    monkeypatch.setattr(deps, "_sync_venv", lambda uv, py, env: seen.append(py) or True)
    assert deps._up_python(deps.get("python"), explicit=True)[0] == "updated"
    assert seen == [str(root / "cpython-3.12.15-linux-x86_64-gnu/bin/python3.12")]


def test_python_move_that_fails_puts_back_the_exact_venv(st, monkeypatch):
    root = st / "tools/python"
    b = root / "cpython-3.12.15-linux-x86_64-gnu/bin/python3.12"
    b.parent.mkdir(parents=True)
    b.write_text("")
    (deps.LINK_DIR / "uv").write_text("")
    venv = st / "code/server/.venv"
    monkeypatch.setattr(deps, "_venv_python", lambda: venv / "bin/python")
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").symlink_to("/usr/bin/python3")
    (venv / "marker").write_text("old venv")
    monkeypatch.setattr(deps, "_run", lambda cmd, **kw: (0, ""))
    monkeypatch.setattr(deps, "installed", lambda n: {"version": "3.12", "where": "/usr/bin/python3", "managed": False,
                                                     "detail": ""})

    def broken_sync(uv, py, env):                    # uv removed the old venv, then the install failed
        shutil.rmtree(venv)
        venv.mkdir()
        return False
    monkeypatch.setattr(deps, "_sync_venv", broken_sync)
    with pytest.raises(deps.DepError):
        deps._up_python(deps.get("python"), explicit=True)
    assert (venv / "marker").read_text() == "old venv"
    assert os.readlink(venv / "bin/python") == "/usr/bin/python3"
    assert not venv.with_name(".venv.pre-python").exists()


# ---- adapted at integration (2.0.0a70): a server already in use keeps its own tools ----------------------------
def test_node_links_never_shadow_a_node_the_server_has(st, monkeypatch, tmp_path):
    """/usr/local/bin comes before /usr/bin: a link there would move every program of the server onto our Node."""
    c = deps.get("node")
    sysbin = tmp_path / "sysbin"
    (sysbin / "node").write_text("#!/bin/sh\necho v18.0.0\n")
    (sysbin / "node").chmod(0o755)
    monkeypatch.setattr(deps, "fetch_verified", _fake_fetch(_node_tarball(c["version"])))
    monkeypatch.setattr(deps, "node_required", lambda: (0, 0, 0))
    assert deps._up_node(c)[0] in ("installed", "updated")
    assert not os.path.lexists(deps.LINK_DIR / "node")           # the server's Node.js stays the one on PATH
    assert os.path.islink(deps.LINK_DIR / "npm")                 # nothing else named npm: linked
    assert deps.node_bin() == st / "tools/nodejs/current/bin/node"   # Harness Maxxing still uses its own


def test_auto_update_keeps_a_uv_that_is_not_ours(st, monkeypatch):
    (deps.LINK_DIR / "uv").write_text("#!/bin/sh\necho 'uv 0.9.0'\n")
    (deps.LINK_DIR / "uv").chmod(0o755)
    monkeypatch.setattr(deps, "fetch_verified", lambda *a, **k: pytest.fail("downloaded"))
    res, text = deps._up_uv(deps.get("uv"))
    assert res == "skipped" and "not ours" in text
    assert "0.9.0" in (deps.LINK_DIR / "uv").read_text()


def test_auto_update_keeps_a_working_venv_in_place(st, monkeypatch):
    """`maxxing update` (--auto) never rebuilds the server venv while the service and the crons use it."""
    monkeypatch.setattr(deps, "installed", lambda n: {"version": "3.12", "where": "/usr/bin/python3.12",
                                                     "managed": False, "detail": ""})
    monkeypatch.setattr(deps, "_run", lambda *a, **k: pytest.fail("ran " + str(a[0])))
    monkeypatch.setattr(deps, "_sync_venv", lambda *a: pytest.fail("venv rebuilt"))
    res, text = deps._up_python(deps.get("python"))
    assert res == "ok" and "kept" in text
    assert [r["result"] for r in deps.update(["python"], log=lambda s: None, explicit=False)] == ["ok"]


def test_verify_rehashes_only_changed_files_and_doctor_asks_versions_once(st, tmp_path, monkeypatch):
    f = tmp_path / "tool.bin"
    f.write_bytes(b"A" * 1000)
    deps.write_record("uv", {"version": "1", "files": {str(f): deps.file_sha(f)}})
    monkeypatch.setattr(deps, "owned_paths", lambda name: [])
    asked = {"n": 0}

    def fake_installed(name):
        asked["n"] += 1
        return {"version": "1" if name == "uv" else None, "where": "", "managed": True, "detail": ""}
    monkeypatch.setattr(deps, "installed", fake_installed)
    hashed = {"n": 0}
    real = deps.file_sha

    def counting(p):
        hashed["n"] += 1
        return real(p)
    monkeypatch.setattr(deps, "file_sha", counting)
    assert [r["level"] for r in deps.verify(["uv"])] == ["ok"]
    assert [r["level"] for r in deps.verify(["uv"])] == ["ok"]
    assert hashed["n"] == 1                                     # unchanged: the second check reuses the hash
    assert [r["level"] for r in deps.verify(["uv"], fresh=True)] == ["ok"]
    assert hashed["n"] == 2                                     # `maxxing deps verify`: hashed again, no cache
    m = f.stat().st_mtime_ns
    f.write_bytes(b"B" * 1000)                                  # same size, mtime put back: ctime still moves
    os.utime(f, ns=(m, m))
    assert [r["level"] for r in deps.verify(["uv"])] == ["fail"]
    asked["n"] = 0
    cmd_core.check_managed_deps()
    assert asked["n"] == len(deps.load())                        # doctor: one `installed()` per component


def test_concurrent_record_writes_keep_every_entry(st):
    errors = []

    def write(i):
        try:
            for j in range(15):
                deps.write_record(f"t{i}", {"version": str(j), "files": {}})
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=write, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errors == [] and set(deps.read_record()) == {f"t{i}" for i in range(8)}
    assert not list(deps.record_path().parent.glob("*.tmp"))


def test_failed_voice_model_update_keeps_the_old_model(st, monkeypatch, tmp_path):
    from maxxing import voice
    models = tmp_path / "models"
    monkeypatch.setattr(voice, "models_dir", lambda: models)
    monkeypatch.setattr(voice, "settings", lambda: {"engine": "local", "model": "base"})
    monkeypatch.setattr(voice, "local_installed", lambda: True)
    (models / "base").mkdir(parents=True)
    for f in ("model.bin", "config.json"):
        (models / "base" / f).write_text("old")
    deps.write_record("whisper", {"base": "0" * 40})
    c = {"revisions": {"base": "1" * 40}}

    def broken(name):
        (models / name).mkdir()
        (models / name / "model.bin").write_text("partial")
        raise voice.VoiceError(502, "download_failed", "network down")
    monkeypatch.setattr(voice, "download_model", broken)
    with pytest.raises(voice.VoiceError):
        deps._up_whisper(c)
    assert (models / "base" / "model.bin").read_text() == "old" and voice.model_present("base")
    assert deps.read_record()["whisper"]["base"] == "0" * 40

    def ok(name):
        (models / name).mkdir()
        for f in ("model.bin", "config.json"):
            (models / name / f).write_text("new")
    monkeypatch.setattr(voice, "download_model", ok)
    assert deps._up_whisper(c)[0] == "installed"
    assert (models / "base" / "model.bin").read_text() == "new" and not (models / "base.old").exists()


def test_check_json_stays_json_when_osv_is_unreachable(mx, monkeypatch, capsys):
    def down(timeout=30):
        raise OSError("no route")
    monkeypatch.setattr(deps, "check", down)
    assert cli.main(["deps", "check", "--json"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["checked"] == 0 and r["vulnerable"] == [] and "no route" in r["skipped"]


def test_check_exit_code_vulnerable_vs_notified(mx, monkeypatch, capsys):
    found = {"checked": 4, "vulnerable": [{"where": "pip", "name": "x", "version": "1", "ids": ["GHSA-x"]}]}
    monkeypatch.setattr(deps, "check", lambda timeout=30: found)
    sent = []
    monkeypatch.setattr(deps, "notify_vulnerable", lambda r: sent.append(r) or True)
    assert cli.main(["deps", "check"]) == 1 and not sent                  # scripts: 1 = something vulnerable
    assert cli.main(["deps", "check", "--notify"]) == 0 and sent == [found]   # weekly job: reported, not "failed"


# kept here: test_videos.py and test_voice.py are skipped as a whole without ffmpeg, this test needs none
def test_pdf_into_an_uncreatable_folder_raises_system_exit(st, monkeypatch, tmp_path):
    from maxxing import cmd_video
    monkeypatch.setattr(cmd_video, "browser", lambda: tmp_path / "chrome")
    (tmp_path / "file").write_text("x")
    with pytest.raises(SystemExit) as e:
        cmd_video.pdf(str(tmp_path / "page.html"), tmp_path / "file" / "o.pdf")
    assert str(e.value).startswith("PDF failed:")


def test_cli_voice_download_prints_failures_to_stderr(st, monkeypatch, capsys):
    from maxxing import voice

    def offline(name):
        raise OSError("network is unreachable")
    monkeypatch.setattr(voice, "download_model", offline)
    assert cli.main(["voice", "download", "tiny"]) == 1
    assert "network is unreachable" in capsys.readouterr().err

    def refused(name):
        raise voice.VoiceError(503, "not_installed", "local transcription is not installed")
    monkeypatch.setattr(voice, "download_model", refused)
    assert cli.main(["voice", "download", "tiny"]) == 1
    cap = capsys.readouterr()
    assert "not installed" in cap.err and "error:" not in cap.out


def test_a_failed_scrapling_reinstall_does_not_claim_to_keep_a_removed_venv(st, monkeypatch):
    c = deps.get("scrapling")
    final = deps.scrapling_dir() / f"{c['version']}-{deps.lock_hash(c)}"
    final.mkdir(parents=True)                                  # `current` -> `final`, but bin/scrapling is gone
    (deps.scrapling_dir() / "current").symlink_to(final)
    monkeypatch.setattr(deps, "uv_bin", lambda: "/bin/uv")
    monkeypatch.setattr(deps, "uv_env", lambda: {})
    monkeypatch.setattr(deps, "get", lambda name, _g=deps.get: _g(name) if name != "python" else {"version": "3.12"})
    monkeypatch.setattr(deps, "_run", lambda *a, **k: (1, "uv is gone"))
    with pytest.raises(deps.DepError) as e:
        deps._up_scrapling(c)
    assert "kept the previous one" not in str(e.value) and "uv is gone" in str(e.value)


def test_a_tool_that_prints_a_non_utf8_byte_or_cannot_run_gives_a_code(st):
    code, out = deps._run(["printf", r"\377"])
    assert code == 0 and isinstance(out, str)
    assert deps._run(["printf", "a\x00b"])[0] == 127              # a NUL in an argument: ValueError before
    assert deps._run(["/"])[0] == 127                              # PermissionError


def test_a_record_that_is_not_an_object_is_replaced_not_a_crash(st):
    deps.record_path().parent.mkdir(parents=True, exist_ok=True)
    for text in ("[]", "[" * 100000):
        deps.record_path().write_text(text)
        assert deps.read_record() == {}
        deps.write_record("x", {"version": "1"})
        assert deps.read_record()["x"]["version"] == "1"


def test_a_lockfile_that_is_a_list_or_too_deep_gives_no_packages(tmp_path):
    from maxxing import depcheck
    lock = tmp_path / "package-lock.json"
    for text in ("[]", "[" * 100000, '{"packages": []}'):
        lock.write_text(text)
        assert depcheck.npm_packages(lock) == []


def test_drop_other_libc_reads_the_string_form_like_npm(tmp_path):
    nm = tmp_path / "nm"
    for name, libc in (("@rspack/binding-linux-x64-musl", "musl"), ("glibc-one", "glibc")):
        d = nm / name
        d.mkdir(parents=True)
        (d / "package.json").write_text(json.dumps({"libc": libc}))
    assert deps.drop_other_libc(nm, "glibc") == ["@rspack/binding-linux-x64-musl"]


@pytest.mark.parametrize("rec", [{"uv": "x"}, {"uv": {"files": ["a"]}}, {"uv": {"files": None}}, {"remotion": [1]},
                                 {"uv": {"files": {"/x\u0000y": "a"}}}])
def test_verify_reports_on_a_damaged_record_instead_of_crashing(st, rec):
    deps.record_path().write_text(json.dumps(rec))
    out = deps.verify(["uv"], versions={"uv": "0.1.0"})
    assert out and out[0]["name"] == "uv"
    assert isinstance(deps.read_record().get("remotion", {}).get("lock", ""), str | type(None))


def test_node_update_replaces_a_version_folder_left_without_node(st, monkeypatch, tmp_path):
    c = deps.get("node")
    tb = tmp_path / "node.tar.xz"
    with tarfile.open(tb, "w:xz") as tf:
        data = f"#!/bin/sh\necho v{c['version']}\n".encode()
        ti = tarfile.TarInfo(f"node-v{c['version']}/bin/node")
        ti.size, ti.mode = len(data), 0o755
        tf.addfile(ti, io.BytesIO(data))
    monkeypatch.setattr(deps, "fetch_verified", lambda url, sha, dest, timeout=600: (Path(dest).write_bytes(tb.read_bytes()), dest)[1])
    monkeypatch.setattr(deps, "node_required", lambda: (0, 0, 0))
    final = deps.node_dir() / c["version"]
    (final / "lib").mkdir(parents=True)                 # a removal that stopped half way
    (final / "lib" / "junk").write_text("x")
    r = deps._update(["node"], log=lambda s: None, explicit=True)
    assert r[0]["result"] in ("installed", "updated", "ok"), r
    assert (final / "bin" / "node").exists() and not (final / "lib").exists()
    assert not (deps.node_dir() / f".{c['version']}.new").exists()


def test_scrapling_wrappers_work_with_a_space_in_the_state_path(tmp_path, monkeypatch):
    state = tmp_path / "my state"
    (state / "tools").mkdir(parents=True)
    monkeypatch.setattr(config, "STATE", state)
    deps.LINK_DIR.mkdir(parents=True, exist_ok=True)
    cur = deps.scrapling_dir() / "current" / "bin"
    cur.mkdir(parents=True)
    (cur / "python").write_text("#!/bin/sh\necho RAN \"$PLAYWRIGHT_BROWSERS_PATH\"\n")
    (cur / "python").chmod(0o755)
    deps._scrapling_wrappers(cur.parent)
    r = subprocess.run([str(deps.LINK_DIR / "scrapling-python")], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0 and r.stdout.strip() == f"RAN {deps.browsers_dir()}"


def test_claude_code_is_optional_with_another_engine(monkeypatch):
    """Anthropic refuses some servers: with another engine Claude Code is not wanted, and an automatic update does
    not try to install it (a refused download every run, with an alert each time); naming it still installs it."""
    from maxxing import engines
    monkeypatch.setattr(config, "load_config", lambda: {"engine": "claude-code"})
    assert deps.claude_needed() and deps.wanted("claude")
    monkeypatch.setattr(engines, "active", lambda cfg: "codex")
    assert not deps.claude_needed() and not deps.wanted("claude")
    monkeypatch.setattr(deps, "installed", lambda name: {"version": None, "managed": False, "where": None, "detail": ""})
    res, text = deps._up_claude(deps.get("claude"), explicit=False)
    assert res == "skipped" and "maxxing deps update claude" in text

    def refused(*a, **k):
        raise deps.DepError("download failed (403)")
    monkeypatch.setattr(deps, "fetch_verified", refused)
    with pytest.raises(deps.DepError):                      # asked for by name: it is really tried
        deps._up_claude(deps.get("claude"), explicit=True)
