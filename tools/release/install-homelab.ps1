# Started by "Install Homelab.cmd": makes sure there is an Ubuntu in WSL, then runs the installer in it.
$ErrorActionPreference = 'Stop'; $env:WSL_UTF8 = '1'
$here = Split-Path -Parent $PSCommandPath; $pack = Split-Path -Parent $here
function Stop-Here($t) { Write-Host "`n$t"; Read-Host 'Enter closes this window' | Out-Null; exit 1 }
if ([Environment]::OSVersion.Version.Build -lt 19041) { Stop-Here 'Windows 10 version 2004 or newer is needed.' }
$have = @(); try { $have = @(& wsl.exe -l -q 2>$null | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^(Ubuntu|Debian)' }) } catch { }
if (-not $have) {
    Write-Host 'Installing Ubuntu for Windows. It asks for a new user name and password: remember them.'
    & wsl.exe --install -d Ubuntu-24.04
    $have = @(& wsl.exe -l -q 2>$null | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^(Ubuntu|Debian)' })
    if (-not $have) { Stop-Here 'Restart the PC, let Ubuntu finish its set-up, then start "Install Homelab.cmd" again.' }
}
$distro = $have[0]; Write-Host "Using $distro."
for ($try = 1; $try -le 2; $try++) {
    & wsl.exe -d $distro --cd "$pack" -- bash ./install-homelab-wsl.sh
    if ($LASTEXITCODE -ne 3) { break }
    Write-Host 'Starting WSL again...'; & wsl.exe --terminate $distro; Start-Sleep 3
}
if ($LASTEXITCODE -ne 0) { Stop-Here 'It did not finish, see above. It can be started again.' }
Write-Host "`nHomelab is installed: http://localhost:8791"; Read-Host 'Enter closes this window' | Out-Null
