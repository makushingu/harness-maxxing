# Removes Harness Maxxing from Windows (installed by install.ps1, through WSL 2). Each step asks first.
#
#   irm https://raw.githubusercontent.com/makushingu/harness-maxxing/stable/uninstall.ps1 | iex
#
# What it does:
#   1. removes Harness Maxxing from its WSL distribution (maxxing uninstall: the service, the code, the commands);
#      your workspace (projects, memory, files) is kept unless you answer yes to the question maxxing asks;
#   2. removes the scheduled task "Harness Maxxing (WSL)" that keeps the distribution running;
#   3. offers to delete the distribution itself (wsl --unregister) - ONLY when install.ps1 created it, and only on
#      your yes: everything inside it is lost, the workspace too.
# WSL stays installed: other programs may use it (turn it off in Windows features if you want).
#
# Settings: $env:HM_DISTRO = "Ubuntu-24.04" (the distribution; read from the install record when not set),
#           $env:HM_YES = "1" (answers yes to steps 1 and 2, never to step 3).

$ErrorActionPreference = "Stop"
$env:WSL_UTF8 = "1"

$TaskName = "Harness Maxxing (WSL)"
$record = Join-Path $env:LOCALAPPDATA "HarnessMaxxing\wsl-install.json"
$info = $null
if (Test-Path $record) { try { $info = Get-Content $record -Raw | ConvertFrom-Json } catch { } }
$Distro = if ($env:HM_DISTRO) { $env:HM_DISTRO } elseif ($info -and $info.distro) { [string]$info.distro } else { "Ubuntu-24.04" }

function Say($text) { Write-Host "  $text" }
function Ok($text) { Write-Host "  + $text" -ForegroundColor Green }
function Ask($question) {
    if ($env:HM_YES -eq "1") { return $true }
    $a = Read-Host "  $question [y/N]"
    return ($a -match "^(y|yes|o|oui)$")
}
function Wsl-Out {
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { $out = & wsl.exe @args 2>&1 | Out-String } catch { $out = "" }
    $ErrorActionPreference = $old
    return ($out -replace "`0", "")
}

Write-Host ""
Write-Host "  Harness Maxxing - removal on Windows (WSL 2)" -ForegroundColor Cyan
Write-Host ""

$hasWsl = [bool](Get-Command wsl.exe -ErrorAction SilentlyContinue)
$exists = $false
if ($hasWsl) {
    $exists = [bool]((Wsl-Out --list --quiet) -split "`r?`n" | Where-Object { $_.Trim() -eq $Distro })
}

# ---- 1. inside the distribution ---------------------------------------------------------------
if ($exists) {
    if (Ask "Remove Harness Maxxing from $Distro (maxxing uninstall)?") {
        & wsl.exe -d $Distro -u root --exec bash -c "command -v maxxing >/dev/null 2>&1 && maxxing uninstall || echo 'maxxing is not installed in this distribution.'"
        if ($LASTEXITCODE -ne 0) { Say "! maxxing uninstall stopped (see above); the next steps go on." } else { Ok "removed from $Distro" }
    }
} else {
    Say "no distribution named $Distro (set `$env:HM_DISTRO if you used another): nothing to remove inside."
}

# ---- 2. the scheduled task --------------------------------------------------------------------
$task = $null
try { $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
if ($task) {
    if (Ask "Remove the scheduled task '$TaskName'?") {
        try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Ok "task removed"
    }
} else {
    Say "no scheduled task '$TaskName'."
}

# ---- 3. the distribution (only when install.ps1 created it) -----------------------------------
if ($exists -and $info -and $info.created -and $info.distro -eq $Distro) {
    Write-Host ""
    Say "$Distro was installed by install.ps1. Deleting it removes EVERYTHING inside it (your workspace too)."
    $a = Read-Host "  Type the name of the distribution to delete it ($Distro), or Enter to keep it"
    if ($a -eq $Distro) {
        & wsl.exe --unregister $Distro
        if ($LASTEXITCODE -eq 0) { Ok "$Distro deleted"; Remove-Item $record -ErrorAction SilentlyContinue }
    } else {
        Say "$Distro kept."
    }
} elseif ($exists) {
    Say "$Distro was not created by install.ps1 (or the record is missing): it is kept. To delete it yourself: wsl --unregister $Distro"
}
Write-Host ""
Ok "done."
Write-Host ""
