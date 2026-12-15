"""Windows through WSL 2: install.ps1 prepares the distribution, install.sh then runs in it like on a server, with
the access and the last screen of a PC. install.sh is sourced with MAXXING_INSTALL_LIB=1: nothing here is changed."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "install.sh"
PS1 = (ROOT / "install.ps1").read_text()


def sh(snippet: str, tmp_path, kernel: str) -> subprocess.CompletedProcess:
    (tmp_path / "osrelease").write_text(kernel + "\n")
    return subprocess.run(["bash", "-c", f'MAXXING_INSTALL_LIB=1 source "{INSTALL}"; set +e; {snippet}'],
                          capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", "HOME": "/root", "PROC_VERSION": str(tmp_path / "osrelease")})


def test_wsl_is_told_by_its_kernel(tmp_path):
    assert sh("is_wsl && echo yes", tmp_path, "6.6.87.2-microsoft-standard-WSL2").stdout.strip() == "yes"
    assert sh("is_wsl || echo no", tmp_path, "7.0.0-30-generic").stdout.strip() == "no"


def test_wsl_gets_local_access_without_a_question(tmp_path):
    snippet = 'cfg_get() { :; }; section() { :; }; ok() { :; }; has_tty() { return 1; }; dns_check() { :; }; ' \
              'ACCESS=""; choose_access >/dev/null 2>&1; echo "access=$ACCESS"'
    assert "access=local" in sh(snippet, tmp_path, "6.6.87.2-microsoft-standard-WSL2").stdout


def test_the_windows_script_runs_the_same_installer_as_root_with_systemd_on():
    assert "raw.githubusercontent.com/makushingu/harness-maxxing/$Branch/install.sh" in PS1
    assert "systemd=true" in PS1 and "/etc/wsl.conf" in PS1
    assert "--exec bash -c" in PS1 and " -- bash" not in PS1.split("# Settings")[1]   # one parsing only: no shell in between
    conf = next(line for line in PS1.splitlines() if line.strip().startswith("$conf ="))
    assert conf.count('"') == 2                       # Windows PowerShell 5 drops double quotes passed to a program
    assert "Register-ScheduledTask" in PS1 and "sleep infinity" in PS1


def test_doctor_knows_wsl(tmp_path):
    from maxxing import cmd_core
    (tmp_path / "osr").write_text("6.6.87.2-microsoft-standard-WSL2\n")
    none = tmp_path / "no-systemd"
    c = cmd_core.check_wsl(str(tmp_path / "osr"), str(none))
    assert c and c["level"] == cmd_core.WARN and "wsl.conf" in c["fix"]
    none.mkdir()
    c = cmd_core.check_wsl(str(tmp_path / "osr"), str(none))
    assert c and c["level"] == cmd_core.INFO and "Harness Maxxing (WSL)" in c["detail"]
    (tmp_path / "osr").write_text("7.0.0-30-generic\n")
    assert cmd_core.check_wsl(str(tmp_path / "osr"), str(none)) is None


def test_windows_uninstall_script_undoes_the_installer():
    un = (ROOT / "uninstall.ps1").read_text()
    assert "maxxing uninstall" in un and "Unregister-ScheduledTask" in un and "--unregister" in un
    assert "wsl-install.json" in un and "wsl-install.json" in PS1
    assert "--proto '=https' --tlsv1.2" in PS1
    assert '"stable"' in PS1.split("HM_BRANCH) {")[1][:80]


def test_a_cancelled_install_creates_nothing_on_windows():
    """Answering no to "Continue the installation?" exited 0: install.ps1 then wrote its file and the start-up task."""
    sh_main = INSTALL.read_text().split("\nmain() {", 1)[1]
    assert 'Stopped - nothing was changed."; exit 3' in sh_main
    before_task = PS1.split("Save-InstallInfo $CreatedByUs")[0]
    assert "if ($LASTEXITCODE -eq 3) {" in before_task and "exit 0" in before_task.split("$LASTEXITCODE -eq 3")[1]


@pytest.mark.parametrize("before", ["[boot]\nsystemd=false\n", "[network]\nhostname=pc\n[boot]\nsystemd = false\ncommand=x\n", "", None])
def test_wsl_conf_ends_with_systemd_on_only(before, tmp_path):
    """systemd=true was added under [boot] next to systemd=false; the next run saw "true" and changed nothing."""
    conf = next(line for line in PS1.splitlines() if line.strip().startswith("$conf ="))
    cmd = conf.split('"')[1]
    f = tmp_path / "wsl.conf"
    if before is not None:
        f.write_text(before)
    assert subprocess.run(["bash", "-c", cmd.replace("/etc/wsl.conf", str(f))]).returncode == 0
    lines = [x.replace(" ", "") for x in f.read_text().splitlines()]
    assert [x for x in lines if x.startswith("systemd")] == ["systemd=true"]
    assert lines[lines.index("systemd=true") - 1] == "[boot]"


def test_a_failed_wsl_install_is_not_announced_as_done():
    step = PS1.split("& wsl.exe --install --no-distribution", 1)[1].split("WSL is installed", 1)[0]
    assert "if ($LASTEXITCODE -ne 0) { Stop-Install" in step


def test_the_last_screen_shows_the_port_the_installer_chose(tmp_path):
    assert 'Ok "Harness Maxxing answers on http://localhost:$Port in the browser' in PS1
    pattern = PS1.split("--exec grep -oE '", 1)[1].split("'", 1)[0]
    f = tmp_path / "config.json"
    f.write_text('{\n  "workspace": "/root/maxxing",\n  "bind": "127.0.0.1",\n  "port": 8790,\n  "x": {"port": 1}\n}\n')
    out = subprocess.run(["grep", "-oE", pattern, str(f)], capture_output=True, text=True).stdout
    assert out.strip() == '"port": 8790' and re.search(r'(\d+)', out).group(1) == "8790"


def test_a_distribution_we_made_is_remembered_before_anything_can_fail():
    made = PS1.split('Ok "$Distro installed"', 1)[0]
    assert made.rstrip().endswith("Save-InstallInfo $true")
    assert PS1.index("Save-InstallInfo $true") < PS1.index("the installer stopped")
