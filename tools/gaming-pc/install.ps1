# Homelab PC helper - installer for the gaming PC (Windows 10/11). Run "Install Homelab PC helper.bat" (it asks for
# administrator rights and starts this script). Safe to run again: every step checks first and skips what is done.
#
#   -NoAI        only the helper (power manager): no Ollama, no Docker containers
#   -Models a,b  Ollama models to download (default: moondream, llama3.2:3b, gemma3:12b)
#   -NewCode     only make a new pairing code (when the server lost the pairing)
#   -NoDocker    Ollama yes, but no Docker Desktop / containers (e.g. C: nearly full). Also automatic when C: has < 25 GB free.
#   -ModelsDir   folder for Ollama's models (default: keep the user's OLLAMA_MODELS, or Ollama's own default)

param(
    [switch]$NoAI,
    [string[]]$Models = @('moondream', 'llama3.2:3b', 'gemma3:12b'),
    [switch]$NewCode,
    [switch]$NoDocker,
    [string]$ModelsDir = ''
)

# `-Models a,b,c` through `powershell -File` arrives as ONE string: split it (fix 2026-11-15)
$Models = @($Models | ForEach-Object { $_ -split '[,; ]+' } | Where-Object { $_ })

# 'Continue': Windows PowerShell 5.1 turns a program's progress text (winget, ollama, docker) into errors under 'Stop'
$ErrorActionPreference = 'Continue'
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Program = Join-Path $env:ProgramFiles 'HomelabPCHelper'
$Data = Join-Path $env:ProgramData 'HomelabPCHelper'
$TaskName = 'Homelab PC helper'
$Ports = @(@{ p = 8795; n = 'helper' }, @{ p = 11434; n = 'Ollama' }, @{ p = 8000; n = 'whisper' }, @{ p = 3003; n = 'Immich ML' })
$WhisperModel = 'Systran/faster-whisper-large-v3'
$Todo = New-Object System.Collections.Generic.List[string]

function Step($t) { Write-Host ''; Write-Host "== $t" -ForegroundColor Cyan }
function Ok($t) { Write-Host "   OK  $t" -ForegroundColor Green }
function Warn($t) { Write-Host "   !!  $t" -ForegroundColor Yellow; $Todo.Add($t) }
function Have($cmd) { return [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'Please start "Install Homelab PC helper.bat" (it asks for administrator rights).' -ForegroundColor Red
    exit 1
}

# ---- the folder with the settings: only Administrators and Windows itself may read it (it holds the token)
New-Item -ItemType Directory -Force -Path $Program, $Data | Out-Null
& icacls $Data /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
$cfgPath = Join-Path $Data 'config.json'
$cfg = if (Test-Path $cfgPath) { Get-Content $cfgPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{ token = ''; code = ''; tries = 0; games = @() } }
foreach ($k in 'token', 'code', 'tries', 'games') { if (-not ($cfg.PSObject.Properties.Name -contains $k)) { $cfg | Add-Member $k '' } }

function New-Code {
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $b = New-Object byte[] 4
    $rng.GetBytes($b)
    $v = [long][BitConverter]::ToUInt32($b, 0)
    return ([string]($v % 1000000)).PadLeft(6, '0')
}

if ($NewCode -or -not $cfg.token) {
    $cfg.code = New-Code
    $cfg.tries = 0
}
$cfg | ConvertTo-Json -Depth 5 | Set-Content -Path $cfgPath -Encoding UTF8
if ($NewCode) {
    Write-Host ''
    Write-Host "New pairing code: $($cfg.code)" -ForegroundColor Green
    Write-Host 'In the Homelab app: Server > Gaming PC > Pair, and type this code.'
    exit 0
}

# ---- the home network (for the firewall rules)
Step 'Home network'
$route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object RouteMetric | Select-Object -First 1
$ip = Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $route.InterfaceIndex | Where-Object { $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1
$bytes = ([System.Net.IPAddress]$ip.IPAddress).GetAddressBytes()
$len = [int]$ip.PrefixLength
$oct = @()
for ($i = 0; $i -lt 4; $i++) {
    $bits = [math]::Max(0, [math]::Min(8, $len - 8 * $i))
    $m = 256 - [int][math]::Pow(2, 8 - $bits)
    $oct += ([int]$bytes[$i] -band $m)
}
$Subnet = ($oct -join '.') + '/' + $len
$adapter = Get-NetAdapter -InterfaceIndex $route.InterfaceIndex
Ok "This PC: $($ip.IPAddress) on $Subnet via '$($adapter.Name)' ($($adapter.MacAddress))"
if ($adapter.PhysicalMediaType -notmatch '802\.3') { Warn 'This PC is on Wi-Fi. Wake-on-LAN needs the network CABLE: plug the PC in with a cable.' }

# ---- Wake-on-LAN on the wired card(s), and no Fast Startup (it breaks waking from "shut down")
Step 'Wake-on-LAN'
foreach ($a in (Get-NetAdapter -Physical | Where-Object { $_.PhysicalMediaType -match '802\.3' })) {
    try { Set-NetAdapterPowerManagement -Name $a.Name -WakeOnMagicPacket Enabled -ErrorAction Stop; Ok "magic packet on for '$($a.Name)'" } catch { Warn "could not switch on Wake-on-LAN for '$($a.Name)' ($_)" }
    foreach ($kw in '*WakeOnMagicPacket', '*ModernStandbyWoLMagicPacket') {
        try { Set-NetAdapterAdvancedProperty -Name $a.Name -RegistryKeyword $kw -RegistryValue 1 -ErrorAction Stop } catch { }
    }
    try { Set-NetAdapterAdvancedProperty -Name $a.Name -DisplayName 'Shutdown Wake-On-Lan' -DisplayValue 'Enabled' -ErrorAction Stop } catch { }
    & powercfg /deviceenablewake "$($a.InterfaceDescription)" 2>$null | Out-Null
}
Set-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' -Name HiberbootEnabled -Value 0 -Type DWord
Ok 'Fast Startup off (Wake-on-LAN works from sleep and from shut down)'

# ---- firewall: the helper and the AI ports, only from the home network
Step 'Firewall (home network only)'
Get-NetFirewallRule -Group 'Homelab' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
foreach ($p in $Ports) {
    New-NetFirewallRule -DisplayName "Homelab $($p.n) ($($p.p), home network only)" -Group 'Homelab' -Direction Inbound -Protocol TCP `
        -LocalPort $p.p -RemoteAddress $Subnet -Action Allow -Profile Any | Out-Null
}
Ok "ports $(($Ports | ForEach-Object { $_.p }) -join ', ') open for $Subnet only"

# ---- the helper itself: a scheduled task at logon, with administrator rights (it needs them to sleep the PC)
Step 'Helper'
Copy-Item (Join-Path $Here 'helper.ps1') (Join-Path $Program 'helper.ps1') -Force
Copy-Item (Join-Path $Here 'encode-job.ps1') (Join-Path $Program 'encode-job.ps1') -Force
Copy-Item (Join-Path $Here 'splat-job.ps1') (Join-Path $Program 'splat-job.ps1') -Force   # 1.4: Gaussian splats

# 1.3: film encodes on the graphics card for the Homelab server need ffmpeg with NVENC.
Step "ffmpeg for film encodes on the graphics card"
$ff = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
if (-not $ff) {
    $wg = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($wg) {
        Write-Host "  installing ffmpeg (Gyan.FFmpeg) with winget..."
        & winget.exe install --id Gyan.FFmpeg -e --silent --accept-source-agreements --accept-package-agreements | Out-Null
    } else {
        Write-Host "  winget is not available: install ffmpeg yourself (https://www.gyan.dev/ffmpeg/builds/) for film encodes" -ForegroundColor Yellow
    }
}
$ffPath = ''
$ff = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
if ($ff) { $ffPath = $ff.Source }
if (-not $ffPath) {
    $pkg = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages') -Filter ffmpeg.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pkg) { $ffPath = $pkg.FullName }
}
if ($ffPath) {
    $ConfigPath = Join-Path $Data "config.json"
    $cfgNow = if (Test-Path $ConfigPath) { Get-Content $ConfigPath -Raw | ConvertFrom-Json } else { [pscustomobject]@{} }
    $cfgNow | Add-Member -NotePropertyName ffmpeg -NotePropertyValue $ffPath -Force
    $cfgNow | ConvertTo-Json -Depth 5 | Set-Content -Path $ConfigPath -Encoding UTF8
    $enc = & $ffPath -hide_banner -encoders 2>$null | Out-String
    if ($enc -match 'hevc_nvenc') { Write-Host "  ok: $ffPath (NVENC found)" -ForegroundColor Green }
    else { Write-Host "  ffmpeg found but without NVENC - update the NVIDIA driver" -ForegroundColor Yellow }
}
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Program\helper.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
# second trigger every 5 min: if the helper was killed (LastTaskResult 0x40010004 seen 2026-11-15) it comes back by
# itself; IgnoreNew below means a running helper is left alone
$watch = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$trigger = @($trigger, $watch)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3
try { $h = Invoke-RestMethod -Uri 'http://127.0.0.1:8795/hello' -TimeoutSec 5; Ok "helper $($h.version) answers (starts by itself at every logon)" } catch { Warn "the helper did not answer yet; see $Data\helper.log" }
Write-Host '   Tip: for the server to wake the PC and find it ready, let Windows log in by itself (netplwiz) or just log in once after waking.'

# ---- Sunshine (game streaming to Moonlight)
Step 'Sunshine'
# winget ignores --location for Sunshine's installer, so look for it wherever it is (service, Program Files, G:\Sunshine)
$sunPaths = @((Join-Path $env:ProgramFiles 'Sunshine\sunshine.exe'), 'G:\Sunshine\sunshine.exe', 'E:\Sunshine\sunshine.exe')
$sun = (Get-Service -Name 'SunshineService', 'sunshinesvc' -ErrorAction SilentlyContinue) -or ($sunPaths | Where-Object { Test-Path $_ })
if (-not $sun -and (Have 'winget')) {
    winget install --id LizardByte.Sunshine -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
    $sun = [bool]($sunPaths | Where-Object { Test-Path $_ })
}
if ($sun) { Ok 'Sunshine is installed'; $Todo.Add('Sunshine, once: open https://localhost:47990 on this PC, choose a user name + password, then pair Moonlight on the phone (PIN).') }
else { Warn 'Sunshine is not installed: get it from https://github.com/LizardByte/Sunshine/releases' }

if (-not $NoAI) {
    # ---- Ollama (AI models on the GPU), listening on the home network
    Step 'Ollama'
    $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
    if (-not (Have 'ollama') -and -not (Test-Path $ollama) -and (Have 'winget')) {
        winget install --id Ollama.Ollama -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
    }
    if (Have 'ollama') { $ollama = (Get-Command ollama).Source }
    if (Test-Path $ollama) {
        # The Ollama desktop app's own Settings ("Expose Ollama to the network", "Model location", "Context length")
        # OVERRIDE these environment variables (seen 2026-11-16: it bound 127.0.0.1 only after an app restart).
        Warn 'In the Ollama app (tray icon > Settings) switch ON "Expose Ollama to the network", set "Model location" to the models folder and "Context length" to 8192 - the app ignores the settings below otherwise.'
        [Environment]::SetEnvironmentVariable('OLLAMA_HOST', '0.0.0.0:11434', 'Machine')
        $env:OLLAMA_HOST = '0.0.0.0:11434'
        if ($ModelsDir) {
            New-Item -ItemType Directory -Force -Path $ModelsDir | Out-Null
            [Environment]::SetEnvironmentVariable('OLLAMA_MODELS', $ModelsDir, 'Machine')
            [Environment]::SetEnvironmentVariable('OLLAMA_MODELS', $ModelsDir, 'User')
            $env:OLLAMA_MODELS = $ModelsDir
            Ok "Ollama models go to $ModelsDir"
        }
        Get-Process -Name 'ollama', 'ollama app' -ErrorAction SilentlyContinue | Stop-Process -Force
        Start-Sleep -Seconds 2
        $app = Join-Path (Split-Path $ollama) 'ollama app.exe'
        if (Test-Path $app) { Start-Process $app } else { Start-Process $ollama -ArgumentList 'serve' -WindowStyle Hidden }
        Start-Sleep -Seconds 5
        # All models download at the same time (one after the other took hours); each gets a second try if it fails.
        $env:OLLAMA_HOST = '127.0.0.1:11434'
        $logDir = Join-Path $env:TEMP 'homelab-ollama-pulls'
        New-Item -ItemType Directory -Force -Path $logDir | Out-Null
        $wanted = @($Models)
        foreach ($try in 1, 2) {
            if ($wanted.Count -eq 0) { break }
            Write-Host "   downloading $($wanted -join ', ') at the same time (can take a while)..."
            $jobs = foreach ($m in $wanted) {
                $log = Join-Path $logDir (($m -replace '[^A-Za-z0-9._-]', '_') + '.log')
                [pscustomobject]@{ Model = $m; Log = $log
                    Proc = Start-Process $ollama -ArgumentList 'pull', $m -NoNewWindow -PassThru -RedirectStandardOutput $log -RedirectStandardError "$log.err" }
            }
            $jobs | ForEach-Object { $_.Proc.WaitForExit() }
            $wanted = @()
            foreach ($j in $jobs) {
                if ($j.Proc.ExitCode -eq 0) { Ok "model $($j.Model)" }
                elseif ($try -eq 1) { $wanted += $j.Model }
                else { Warn "model $($j.Model) did not download (log: $($j.Log).err); later: ollama pull $($j.Model)" }
            }
        }
    } else { Warn 'Ollama is not installed: get it from https://ollama.com/download/windows and run this installer again' }

    # ---- Docker Desktop: Immich machine learning + whisper on the GPU
    Step 'Docker (Immich machine learning + whisper)'
    $cFree = [math]::Round((Get-PSDrive C).Free / 1GB, 1)
    if ($NoDocker -or ($cFree -lt 25 -and -not (Have 'docker'))) {
        Warn "Skipping Docker Desktop (C: has $cFree GB free; Docker + its images need ~25 GB there). Ollama still does the AI work. Free space on C: and run this installer again without -NoDocker to add Immich ML + whisper."
    } elseif (-not (Have 'docker')) {
        if (Have 'winget') { winget install --id Docker.DockerDesktop -e --silent --accept-package-agreements --accept-source-agreements | Out-Host }
        Warn 'Docker Desktop was just installed: restart the PC, open Docker Desktop once (accept, "Use WSL 2"), tick Settings > General > "Start Docker Desktop when you sign in", then run this installer again.'
    } else {
        $ai = Join-Path $Data 'ai'
        New-Item -ItemType Directory -Force -Path $ai | Out-Null
        Copy-Item (Join-Path $Here 'docker-compose.yml') (Join-Path $ai 'docker-compose.yml') -Force
        $ok = $true
        & docker info *> $null
        if ($LASTEXITCODE -ne 0) { $ok = $false; Warn 'Docker Desktop is not running: start it, wait for "Engine running", then run this installer again.' }
        if ($ok) {
            Push-Location $ai
            & docker compose pull
            & docker compose up -d
            $code = $LASTEXITCODE
            Pop-Location
            if ($code -eq 0) {
                Ok 'containers started (they start again with Docker Desktop)'
                Write-Host "   downloading the whisper model $WhisperModel..."
                for ($i = 0; $i -lt 30; $i++) {
                    try { Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health' -TimeoutSec 3 | Out-Null; break } catch { Start-Sleep -Seconds 3 }
                }
                try { Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/v1/models/$WhisperModel" -TimeoutSec 1800 | Out-Null; Ok "whisper model $WhisperModel" }
                catch { Write-Host "   (whisper downloads the model by itself on first use)" }
                & docker run --rm --gpus all ubuntu nvidia-smi -L *> $null
                if ($LASTEXITCODE -ne 0) { Warn 'Docker cannot see the GPU: update the NVIDIA driver (Game Ready / Studio) and Docker Desktop; the containers then use the CPU.' }
            } else { Warn 'docker compose failed; see the messages above' }
        }
    }
}

# ---- done
# the wired card that is connected first, then the fastest one (a 2.5GbE port over a 1GbE one), else the card in use (Wi-Fi)
$wired = @(Get-NetAdapter -Physical | Where-Object { $_.PhysicalMediaType -match '802\.3' })
$card = $wired | Sort-Object @{ e = { $_.Status -eq 'Up' }; Descending = $true }, @{ e = { $_.LinkSpeed -match '2\.5|5 G|10 G' -or $_.InterfaceDescription -match '2\.5' }; Descending = $true } | Select-Object -First 1
$wiredMac = if ($card -and $card.Status -eq 'Up') { $card.MacAddress } elseif ($card) { "$($card.MacAddress) (not connected - Wake-on-LAN needs this cable)" } else { $adapter.MacAddress }
$text = @"
Homelab PC helper is installed.

  PAIRING CODE:  $($cfg.code)
  This PC:       $($ip.IPAddress)   (network cable card: $wiredMac)

In the Homelab app on the phone: Server > Gaming PC > Pair, type the code.
(The code works once. A new one: run "New pairing code.bat".)
"@
if ($cfg.token -and -not $cfg.code) { $text = "Homelab PC helper is up to date (already paired with the server).`r`n  This PC: $($ip.IPAddress)   (cable card: $wiredMac)" }
Write-Host ''
Write-Host $text -ForegroundColor Green
$desk = [Environment]::GetFolderPath('Desktop')
Set-Content -Path (Join-Path $desk 'Homelab pairing code.txt') -Value ($text + "`r`n`r`nStill to do:`r`n" + (($Todo | ForEach-Object { " - $_" }) -join "`r`n")) -Encoding UTF8
if ($Todo.Count) {
    Write-Host ''
    Write-Host 'Still to do:' -ForegroundColor Yellow
    $Todo | ForEach-Object { Write-Host " - $_" -ForegroundColor Yellow }
}
Write-Host ''
Write-Host "(This is also saved on the desktop: 'Homelab pairing code.txt'.)"
