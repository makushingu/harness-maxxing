# Harness Maxxing on Windows, through WSL 2 (the Linux that ships with Windows 10 and 11).
#
#   irm https://raw.githubusercontent.com/makushingu/harness-maxxing/stable/install.ps1 | iex
#
# What it does, each step only when it is not done yet:
#   1. turns WSL on (once, needs an administrator PowerShell and a restart of Windows);
#   2. installs an Ubuntu distribution in it (or uses the one named by $env:HM_DISTRO: Ubuntu, Debian, Fedora or Arch based,
#      the Linux installer supports those four families);
#   3. turns systemd on in that distribution (/etc/wsl.conf);
#   4. runs the Linux installer (install.sh) inside it, as root: the same one as on a server;
#   5. adds a task that starts the distribution when you sign in to Windows and keeps it running
#      (Windows stops a WSL distribution nobody uses, and Harness Maxxing with it).
# Harness Maxxing then answers on http://localhost:8787 in the browser of this PC.
#
# Settings (environment variables, all optional):
#   $env:HM_DISTRO = "Ubuntu-24.04"   the WSL distribution to install into (created when missing)
#   $env:HM_BRANCH = "stable"         the branch to install (beta = the test channel)
#   $env:HM_KEEPALIVE = "0"           no task at sign-in (start it yourself: wsl -d <distro>)
# Remove: the uninstall.ps1 next to this file (same address, uninstall.ps1): removes Harness Maxxing from the distribution,
#         the scheduled task, and, only when you say yes, the distribution this script created.

$ErrorActionPreference = "Stop"
$env:WSL_UTF8 = "1"                    # wsl.exe answers in UTF-16 otherwise

$Distro = if ($env:HM_DISTRO) { $env:HM_DISTRO } else { "Ubuntu-24.04" }
$Branch = if ($env:HM_BRANCH) { $env:HM_BRANCH } else { "stable" }
$TaskName = "Harness Maxxing (WSL)"
$Raw = "https://raw.githubusercontent.com/makushingu/harness-maxxing/$Branch/install.sh"

function Say($text) { Write-Host "  $text" }
function Ok($text) { Write-Host "  + $text" -ForegroundColor Green }
function Stop-Install($text) { Write-Host ""; Write-Host "  x $text" -ForegroundColor Red; Write-Host ""; exit 1 }

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Run wsl.exe, return its output as text; $LASTEXITCODE says whether it worked. Never throws.
function Wsl-Out {
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { $out = & wsl.exe @args 2>&1 | Out-String } catch { $out = ""; $global:LASTEXITCODE = 1 }
    $ErrorActionPreference = $old
    return ($out -replace "`0", "")
}

function Distro-Exists {
    $list = Wsl-Out --list --quiet
    return [bool](($list -split "`r?`n") | Where-Object { $_.Trim() -eq $Distro })
}

function As-Root($command) {
    & wsl.exe -d $Distro -u root --exec bash -c $command | Out-Host      # --exec: no second parsing by a shell
    return $LASTEXITCODE
}

# what uninstall.ps1 needs to know: the distribution, and whether this script created it (a distribution that was already
# here is never offered for removal). Written as soon as the distribution is made: a run that fails after it, then a
# second run that finds it there, must still remember it is ours
function Save-InstallInfo($made) {
    try {
        $dir = Join-Path $env:LOCALAPPDATA "HarnessMaxxing"
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $file = Join-Path $dir "wsl-install.json"
        if ((Test-Path $file) -and -not $made) {
            try { $prev = Get-Content $file -Raw | ConvertFrom-Json; if ($prev.distro -eq $Distro -and $prev.created) { $made = $true } } catch { }
        }
        (@{ distro = $Distro; created = $made } | ConvertTo-Json) | Set-Content -Path $file -Encoding UTF8
    } catch { }
}

Write-Host ""
Write-Host "  Harness Maxxing - installation on Windows (WSL 2)" -ForegroundColor Cyan
Write-Host ""

# ---- 1. WSL -----------------------------------------------------------------------------------
if ([Environment]::OSVersion.Version.Build -lt 19041) {
    Stop-Install "Windows 10 version 2004 (build 19041) or later is needed for WSL 2 - update Windows first."
}
$hasWsl = [bool](Get-Command wsl.exe -ErrorAction SilentlyContinue)
if ($hasWsl) { Wsl-Out --status | Out-Null; $hasWsl = ($LASTEXITCODE -eq 0) }
if (-not $hasWsl) {
    if (-not (Test-Admin)) {
        Stop-Install "WSL is not turned on yet. Open PowerShell as administrator (right-click -> Run as administrator) and run this command again."
    }
    Say "turning WSL on (a few minutes)..."
    & wsl.exe --install --no-distribution
    if ($LASTEXITCODE -ne 0) { Stop-Install "WSL could not be turned on (wsl --install --no-distribution, code $LASTEXITCODE). See the message above." }
    Write-Host ""
    Ok "WSL is installed. Restart Windows, then run this command again: it goes on from here."
    Write-Host ""
    exit 0
}
Wsl-Out --set-default-version 2 | Out-Null
Ok "WSL is on"

# ---- 2. the distribution ----------------------------------------------------------------------
$CreatedByUs = $false
if (-not (Distro-Exists)) {
    $CreatedByUs = $true
    Say "installing $Distro (a few minutes)..."
    & wsl.exe --install -d $Distro --no-launch
    if ($LASTEXITCODE -ne 0) { Stop-Install "$Distro could not be installed (wsl --install -d $Distro). See the message above; wsl --list --online shows the names available." }
    if (-not (Distro-Exists)) {
        # older WSL: the distribution is only registered by its first start - done here as root, with no account to create
        $launcher = ($Distro -replace "[-.]", "").ToLower() + ".exe"          # Ubuntu-24.04 -> ubuntu2404.exe
        if (Get-Command $launcher -ErrorAction SilentlyContinue) { & $launcher install --root }
    }
    if (-not (Distro-Exists)) { Stop-Install "$Distro is downloaded but not registered: start it once from the Start menu, then run this command again." }
    Save-InstallInfo $true
    Ok "$Distro installed"
} else {
    Ok "$Distro is already here: Harness Maxxing is installed into it"
}
$version = Wsl-Out --list --verbose
if (($version -split "`r?`n") | Where-Object { $_ -match [regex]::Escape($Distro) -and $_.Trim() -match "\s1\s*$" }) {
    Say "$Distro runs under WSL 1: converting it to WSL 2..."
    & wsl.exe --set-version $Distro 2
    if ($LASTEXITCODE -ne 0) { Stop-Install "$Distro could not be converted to WSL 2 (wsl --set-version $Distro 2)." }
}
if ((As-Root "true") -ne 0) { Stop-Install "$Distro does not start (wsl -d $Distro -u root). See the message above." }

# ---- 3. systemd -------------------------------------------------------------------------------
if ((As-Root "test -d /run/systemd/system") -ne 0) {
    # single quotes only inside: Windows PowerShell 5 loses double quotes on the way to a program
    # a systemd=false line is replaced, not left next to the new one (systemd is off here: the file is rewritten)
    $conf = "sed -i '/^[[:space:]]*systemd[[:space:]]*=/d' /etc/wsl.conf 2>/dev/null; if grep -qs '^\[boot\]' /etc/wsl.conf; then sed -i 's/^\[boot\]/[boot]\nsystemd=true/' /etc/wsl.conf; else printf '\n[boot]\nsystemd=true\n' >> /etc/wsl.conf; fi"
    if ((As-Root $conf) -ne 0) { Stop-Install "could not turn systemd on in /etc/wsl.conf of $Distro." }
    Wsl-Out --terminate $Distro | Out-Null
    Start-Sleep -Seconds 3
    $up = $false
    foreach ($i in 1..20) {
        if ((As-Root "test -d /run/systemd/system") -eq 0) { $up = $true; break }
        Start-Sleep -Seconds 2
    }
    if (-not $up) { Stop-Install "systemd does not start in $Distro. Update WSL (wsl --update), then run this command again." }
}
Ok "systemd runs in $Distro"

# ---- 4. the Linux installer -------------------------------------------------------------------
Say "running the installer inside $Distro..."
Write-Host ""
# curl first (a fresh distribution may not have it): apt, dnf or pacman; any other distribution must bring curl itself
$inner = "command -v curl >/dev/null 2>&1 || { if command -v apt-get >/dev/null 2>&1; then apt-get update -qq && apt-get install -y -qq curl ca-certificates; " +
         "elif command -v dnf >/dev/null 2>&1; then dnf install -y -q curl ca-certificates; " +
         "elif command -v pacman >/dev/null 2>&1; then pacman -Sy --noconfirm curl ca-certificates; " +
         "else echo 'This distribution has no apt, dnf or pacman: install curl in it, then run this command again.' >&2; exit 1; fi; }; " +
         "curl --proto '=https' --tlsv1.2 -fsSL '$Raw' -o /tmp/hm-install.sh && BRANCH='$Branch' bash /tmp/hm-install.sh; rc=`$?; rm -f /tmp/hm-install.sh; exit `$rc"
& wsl.exe -d $Distro -u root --cd "~" --exec bash -c $inner
if ($LASTEXITCODE -eq 3) {                 # the question "Continue the installation?" answered no: nothing is set up
    Write-Host ""; Say "Stopped - nothing was changed."; Write-Host ""; exit 0
}
if ($LASTEXITCODE -ne 0) {
    Stop-Install "the installer stopped (see above). Fix it, then run this command again: every step keeps what is already done."
}

Save-InstallInfo $CreatedByUs

# ---- 5. start with Windows, keep running ------------------------------------------------------
if ($env:HM_KEEPALIVE -ne "0") {
    try {
        # conhost --headless: no console window stays open on the desktop
        $action = New-ScheduledTaskAction -Execute "conhost.exe" -Argument "--headless wsl.exe -d $Distro -u root --exec /bin/sleep infinity"
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
        Start-ScheduledTask -TaskName $TaskName
        Ok "starts when you sign in to Windows and keeps running (task '$TaskName')"
    } catch {
        Say "! the task that keeps it running could not be created ($($_.Exception.Message))"
        Say "  Harness Maxxing runs while a terminal of $Distro is open: wsl -d $Distro"
    }
}

# the port the installer chose (another program on 8787, or PORT given): top-level "port" of config.json, no space in the pattern
$Port = "8787"
$cfg = Wsl-Out -d $Distro -u root --exec grep -oE '^...port.:.[0-9]+' /var/lib/claude-maxxing/config.json
if (($LASTEXITCODE -eq 0) -and ($cfg -match '(\d+)')) { $Port = $Matches[1] }

Write-Host ""
Ok "Harness Maxxing answers on http://localhost:$Port in the browser of this PC."
Say "Open the one-time link printed above to create your password."
Say "A terminal inside it: wsl -d $Distro -u root        Check: wsl -d $Distro -u root -- maxxing doctor"
Write-Host ""
