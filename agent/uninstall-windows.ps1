# Homelab Agent - uninstall / reinstall (Windows)
#
#   .\uninstall-windows.ps1              # stop & remove the service, firewall rule and shortcuts.
#                                        #   KEEPS your data folder (config, cloud, profiles, locator...).
#   .\uninstall-windows.ps1 -Purge       # the above, AND delete the whole install folder (everything).
#   .\uninstall-windows.ps1 -Reinstall   # clean out the service/rule/shortcuts, then run install-windows.ps1
#                                        #   again (your config.toml and data are preserved by the installer).
#   .\uninstall-windows.ps1 -Yes         # don't ask for confirmation.
#
# Run it in an elevated PowerShell (same as the installer). Safe to run more than once.

param(
    [string]$Dir = "$env:ProgramData\HomelabAgent",
    [switch]$Purge,
    [switch]$Reinstall,
    [switch]$Yes
)

$ErrorActionPreference = "Continue"
function Ok($m)   { Write-Host "  [ok]   $m" -ForegroundColor Green }
function Info($m) { Write-Host "  $m" }
function Warn($m) { Write-Host "  [warn] $m" -ForegroundColor Yellow }

# Must be admin to touch scheduled tasks, firewall and ProgramData.
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Warn "Please run this in an elevated PowerShell (Run as administrator)."
    exit 1
}

$task = "Homelab Agent"
$rule = "Homelab Agent"

Write-Host "`nHomelab Agent - uninstall" -ForegroundColor Cyan
Write-Host "Install folder: $Dir`n"

if (-not $Yes -and -not $Reinstall) {
    $what = if ($Purge) { "stop the agent AND DELETE everything in '$Dir' (config, cloud, profiles)" }
            else        { "stop and remove the agent service, but KEEP your data in '$Dir'" }
    if ((Read-Host "This will $what. Continue? [y/N]") -notmatch '^[Yy]') { Info "Cancelled."; exit 0 }
}

# 1) Stop and remove the scheduled task (this is what runs the agent on boot).
schtasks /End /TN $task  2>$null | Out-Null
schtasks /Delete /TN $task /F 2>$null | Out-Null
Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
schtasks /End /TN "Homelab Tunnel" 2>$null | Out-Null
Unregister-ScheduledTask -TaskName "Homelab Tunnel" -Confirm:$false -ErrorAction SilentlyContinue
Ok "Removed the '$task' and 'Homelab Tunnel' scheduled tasks."

# The Claude Watch bridge task is a standalone tool (not exclusive to Homelab - it's useful on its
# own), so a plain uninstall leaves it running; only -Purge (which also deletes all your data) removes it.
if ($Purge -and (Get-ScheduledTask -TaskName "Claude Watch Bridge" -ErrorAction SilentlyContinue)) {
    schtasks /End /TN "Claude Watch Bridge" 2>$null | Out-Null
    Unregister-ScheduledTask -TaskName "Claude Watch Bridge" -Confirm:$false -ErrorAction SilentlyContinue
    Ok "Removed the 'Claude Watch Bridge' scheduled task (the bridge itself, in WSL, is untouched)."
}

# 2) Stop any lingering agent python process (ending the task doesn't always end it) and its cloudflared.
$agentPy = (Join-Path $Dir "agent.py").ToLower()
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { ($_.CommandLine -and $_.CommandLine.ToLower().Contains($agentPy)) -or
                   ($_.ExecutablePath -and $_.ExecutablePath -eq (Join-Path $Dir "cloudflared.exe")) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

# 3) Firewall rule for port 8791.
Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
Ok "Removed the firewall rule."

# 4) Start Menu + Desktop shortcuts the installer created.
foreach ($lnkDir in @([Environment]::GetFolderPath("CommonStartMenu"), [Environment]::GetFolderPath("CommonDesktopDirectory"))) {
    foreach ($name in "Pair Homelab Watch.lnk", "Restart Homelab Server.lnk", "Add Homelab Account.lnk", "Homelab Server Menu.lnk") {
        $lnk = Join-Path $lnkDir $name
        if (Test-Path $lnk) { Remove-Item $lnk -Force -ErrorAction SilentlyContinue }
    }
}
Ok "Removed shortcuts."

# 5) Reinstall or purge.
if ($Reinstall) {
    $installer = Join-Path $PSScriptRoot "install-windows.ps1"
    if (Test-Path $installer) {
        Info "`nReinstalling from $installer ...`n"
        & $installer -Dir $Dir
    } else {
        Warn "install-windows.ps1 isn't next to this script - run it yourself to reinstall."
    }
    exit 0
}

if ($Purge) {
    if (-not $Yes) {
        if ((Read-Host "DELETE the entire '$Dir' folder (config, cloud, everything)? [y/N]") -notmatch '^[Yy]') {
            Info "Kept '$Dir'. Done."; exit 0
        }
    }
    Remove-Item -LiteralPath $Dir -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path $Dir) { Warn "Some files in '$Dir' couldn't be removed (in use?). Delete it manually after a reboot." }
    else { Ok "Deleted '$Dir'." }
} else {
    Info "`nYour data is still in '$Dir' (config.toml, cloud\, profiles.json, locator.json, ...)."
    Info "Re-run install-windows.ps1 to start again with the same settings, or add -Purge to wipe it."
}

Write-Host "`nDone. The agent is stopped and will not start on boot." -ForegroundColor Cyan
