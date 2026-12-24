# The Windows half of Homelab in WSL: phones on the same Wi-Fi can reach it, it keeps running without a window, and it
# starts when you sign in. Everything it changes is listed at the end; -Remove takes it away again.
param([string]$Distro = 'Ubuntu', [switch]$Remove, [switch]$Admin, [string]$Home_ = $env:USERPROFILE)
$ErrorActionPreference = 'Stop'
$ports = 8791, 2283, 8000, 8085, 8096, 8123, 3003, 3005, 9696, 7878
$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    # a copy in the temporary folder: an administrator's window can't always read files inside WSL
    $copy = Join-Path $env:TEMP 'homelab-windows-side.ps1'; Copy-Item $PSCommandPath $copy -Force
    $a = "-NoProfile -ExecutionPolicy Bypass -File `"$copy`" -Distro `"$Distro`" -Admin -Home_ `"$env:USERPROFILE`""; if ($Remove) { $a += ' -Remove' }
    $p = Start-Process powershell.exe -Verb RunAs -ArgumentList $a -Wait -PassThru
    exit $p.ExitCode
}
$rule = 'Homelab (from this network)'; $task = 'Homelab in WSL'
Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
if (Get-Command Get-NetFirewallHyperVRule -ErrorAction SilentlyContinue) { Get-NetFirewallHyperVRule -Name 'Homelab' -ErrorAction SilentlyContinue | Remove-NetFirewallHyperVRule }
if ($Remove) { Write-Host 'Taken away. The settings in .wslconfig stay; the old file is .wslconfig.before-homelab.'; exit 0 }

# WSL shares the PC's own network address (Windows 11 22H2 or newer) and does not stop when no window is open.
$cfg = Join-Path $Home_ '.wslconfig'; $build = [Environment]::OSVersion.Version.Build
$lines = @(); if (Test-Path $cfg) { $lines = @(Get-Content $cfg); if (-not (Test-Path "$cfg.before-homelab")) { Copy-Item $cfg "$cfg.before-homelab" } }
function Set-Wsl([string[]]$l, [string]$key, [string]$value) {
    if ($l -match "^\s*$key\s*=") { return $l }                       # a choice already made is kept
    $at = -1; for ($i = 0; $i -lt $l.Count; $i++) { if ($l[$i] -match '^\s*\[wsl2\]') { $at = $i; break } }
    if ($at -lt 0) { return @($l) + '[wsl2]' + "$key=$value" }
    $after = @(); if ($at + 1 -lt $l.Count) { $after = $l[($at + 1)..($l.Count - 1)] }
    return @($l[0..$at]) + "$key=$value" + $after
}
$lines = @(Set-Wsl $lines 'vmIdleTimeout' '-1')
if ($build -ge 22621) { $lines = @(Set-Wsl $lines 'networkingMode' 'mirrored') }
[IO.File]::WriteAllLines($cfg, [string[]]$lines)

New-NetFirewallRule -DisplayName $rule -Direction Inbound -Action Allow -Protocol TCP -LocalPort $ports -RemoteAddress LocalSubnet -Profile Private, Domain | Out-Null
if (($build -ge 22621) -and (Get-Command New-NetFirewallHyperVRule -ErrorAction SilentlyContinue)) {
    New-NetFirewallHyperVRule -Name 'Homelab' -DisplayName $rule -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts $ports -RemoteAddresses LocalSubnet -Action Allow | Out-Null
}
$who = if ($Admin) { (Get-CimInstance Win32_ComputerSystem).UserName } else { "$env:USERDOMAIN\$env:USERNAME" }
$do = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\wsl.exe" -Argument "-d `"$Distro`" --exec sleep infinity"
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden
Register-ScheduledTask -TaskName $task -Action $do -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $who) -Settings $set -Principal (New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive) | Out-Null

Write-Host "Done:`n - firewall: devices on your own network (set to `"Private`") may reach Homelab`n - Homelab starts when you sign in`n - $cfg"
if ($build -lt 22621) { Write-Host 'This Windows is older than Windows 11 22H2: from other devices use Tailscale or the tunnel, WSL has its own address here.' }
Write-Host 'Restart the PC once, or run: wsl --shutdown'
if ($Admin) { Start-Sleep 6 }
