# Install TightVNC (open source, GPL) as the PC-screen server for the web UI's "PC screen" tab (R9).
# It listens on THIS computer only (loopback); the agent bridges it to the browser after sign-in.
# Run once as administrator:  powershell -ExecutionPolicy Bypass -File screen-setup.ps1
param([string]$Dir = $(if (Test-Path "$env:ProgramData\HomelabAgent\config.toml") { "$env:ProgramData\HomelabAgent" } else { "$env:ProgramData\Homelab" }))
$ErrorActionPreference = "Stop"
$ver = "2.8.85"
$msi = Join-Path $env:TEMP "tightvnc-$ver.msi"
$cfg = Join-Path $Dir "config.toml"
$haveCfg = (Test-Path $cfg) -and ((Get-Content $cfg -Raw) -match "(?m)^vnc_password")
$installed = Test-Path "$env:ProgramFiles\TightVNC\tvnserver.exe"
if ($installed -and -not $haveCfg) {
  # TightVNC is there but the agent does not know its password (an earlier run saved it in the wrong folder): reinstall with a fresh one
  Write-Host "TightVNC is installed but its password is not in $cfg - reinstalling it with a new password ..."
  if (-not (Test-Path $msi)) { Invoke-WebRequest "https://www.tightvnc.com/download/$ver/tightvnc-$ver-gpl-setup-64bit.msi" -OutFile $msi }
  Start-Process msiexec -ArgumentList @("/x", $msi, "/quiet", "/norestart") -Wait
  $installed = $false
}
if (-not $installed) {
  Write-Host "Downloading TightVNC $ver ..."
  if (-not (Test-Path $msi)) { Invoke-WebRequest "https://www.tightvnc.com/download/$ver/tightvnc-$ver-gpl-setup-64bit.msi" -OutFile $msi }
  $pw = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 8 | ForEach-Object { [char]$_ })   # VNC passwords are 8 characters
  $p = @("/i", $msi, "/quiet", "/norestart", "ADDLOCAL=Server", "SERVER_REGISTER_AS_SERVICE=1", "SERVER_ADD_FIREWALL_EXCEPTION=0",
         "SET_USEVNCAUTHENTICATION=1", "VALUE_OF_USEVNCAUTHENTICATION=1", "SET_PASSWORD=1", "VALUE_OF_PASSWORD=$pw",
         "SET_LOOPBACKONLY=1", "VALUE_OF_LOOPBACKONLY=1", "SET_ALLOWLOOPBACK=1", "VALUE_OF_ALLOWLOOPBACK=1",
         "SET_USECONTROLAUTHENTICATION=1", "VALUE_OF_USECONTROLAUTHENTICATION=1", "SET_CONTROLPASSWORD=1", "VALUE_OF_CONTROLPASSWORD=$pw")
  Start-Process msiexec -ArgumentList $p -Wait
  if (Test-Path $cfg) {
    $t = Get-Content $cfg -Raw
    if ($t -notmatch "(?m)^\[screen\]") { Add-Content $cfg "`n[screen]`nvnc_port = 5900`nvnc_password = `"$pw`"" }
    else { $t = $t -replace '(?m)^vnc_password\s*=.*$', "vnc_password = `"$pw`""; if ($t -notmatch "(?m)^vnc_password") { $t = $t -replace "(?m)^\[screen\]", "[screen]`nvnc_password = `"$pw`"" }; Set-Content $cfg $t }
    Write-Host "Saved the screen password in $cfg"
  } else { Write-Host "Add to config.toml:`n[screen]`nvnc_port = 5900`nvnc_password = `"$pw`"" }
}
# the agent reads the screen password when it starts: restart it, then check that the screen server answers
$py = Join-Path $Dir "venv\Scripts\python.exe"
if ((Test-Path $py) -and (Test-Path (Join-Path $Dir "agent.py"))) {
  Write-Host "Restarting the Homelab agent ..."
  Push-Location $Dir; & $py agent.py restart; Pop-Location
}
$up = $false
foreach ($i in 1..10) { try { $c = New-Object Net.Sockets.TcpClient; $c.Connect("127.0.0.1", 5900); $c.Close(); $up = $true; break } catch { Start-Sleep 1 } }
if ($up) { Write-Host "OK: the PC screen server is running. Open Screens > PC screen in the web UI or the app." -ForegroundColor Green }
else { Write-Host "The PC screen server is not answering on port 5900. Check that the 'TightVNC Server' service is running (services.msc), then run this script again." -ForegroundColor Yellow }
