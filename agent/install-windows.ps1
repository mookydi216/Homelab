# Homelab Watch agent for a Windows gaming PC (wake it, get Sunshine ready for Moonlight).
#
# Run ONCE from an Administrator PowerShell, in this folder:
#   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
#
# It sets up:
#   1. Python (winget) and the agent in C:\ProgramData\HomelabAgent
#   2. Sunshine (winget), as a service that starts at boot (streams even at the login screen)
#   3. Wake-on-LAN on the Ethernet card, and turns off "Fast Startup" (it blocks waking from off)
#   4. A firewall rule for the agent's port (8791) on private networks only
#   5. A startup task that runs the agent before anyone logs in
# Then it prints five pairing words for the watch / phone.
#
# Re-running it on a PC that already has the agent only repairs and updates the program, then asks two
# things: how to reach this PC away from home, and whether to make a NEW master control code. Your
# passwords, accounts and settings stay as they are.
#   -Features     also ask the optional-feature questions again (web UI, strict security, Steam, ...)
#   -Unattended   ask nothing: take the default answer everywhere (for scripts and CI)
#   -Tunnel none|quick|https://...   how devices reach this PC away from home, without asking
#   -WebPassword ...                 set the browser UI password without asking
#   -WebUser ...                     the admin username for that sign-in (default: admin)
# It exits with an error when the self-check at the end finds a problem.

param([string]$Dir = "$env:ProgramData\HomelabAgent", [switch]$Unattended, [switch]$Features,
      [string]$Tunnel = "", [string]$WebPassword = "", [string]$WebUser = "")
$ErrorActionPreference = "Stop"
if ($Tunnel -and $Tunnel -notin @("none", "quick") -and -not $Tunnel.StartsWith("https://")) {
    Write-Host "-Tunnel must be none, quick or an https:// address" -ForegroundColor Red
    exit 2
}
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Ok($text) { Write-Host "OK: $text" -ForegroundColor Green }
function Warn($text) { Write-Host "!  $text" -ForegroundColor Yellow }
# Every question goes through Ask, so -Unattended can answer all of them with the default (Enter).
# Windows PowerShell 5.1 turns anything a program writes to stderr into a terminating error while
# $ErrorActionPreference is "Stop" - even with 2>$null. Run programs through this, so only their exit
# code ($LASTEXITCODE) counts.
function Invoke-Native([scriptblock]$Command) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Command } finally { $ErrorActionPreference = $old }
}
function Ask($prompt) {
    if ($Unattended) { Write-Host "$prompt : (default)"; return "" }
    return (Read-Host $prompt)
}

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Please run this from an Administrator PowerShell." -ForegroundColor Red
    exit 1
}

# Any unhandled error stops the script here with a clear message. The installer is idempotent, so
# nothing is left half-broken that re-running won't fix: finished steps are skipped and the failed
# one is retried (the self-check at the end also repairs anything a mid-script stop left missing).
trap {
    Write-Host ""
    Write-Host "!  The installer stopped on an error:" -ForegroundColor Yellow
    Write-Host "     $($_.Exception.Message)" -ForegroundColor Yellow
    Write-Host "   Just re-run this script (as Administrator) - it resumes where it left off." -ForegroundColor Yellow
    Write-Host "   Details, if any, are in $Dir\agent.log" -ForegroundColor Yellow
    exit 1
}
$winget = "winget.exe"
function WingetInstall($id) {
    # --source winget avoids the msstore source (which often fails name resolution: 0x80072ee7).
    & $winget install -e --id $id --source winget --silent --scope machine --accept-package-agreements --accept-source-agreements | Out-Host
}
function RefreshPath {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
# An .exe that actually runs (catches a truncated/corrupt download, which Windows rejects as
# "not a valid application"). Returns $true only if it executes and reports a version.
function Test-Exe($path) {
    if (-not (Test-Path $path)) { return $false }
    try { & $path --version 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}
# Stop the agent for real. Task Scheduler's "End" only stops the process it started; older installs
# ran the agent under cmd.exe, so the actual python.exe (and its cloudflared) kept running with the old
# code and port 8791 - and the next start was a copy that quit at once. That is what made the installer
# wait 90 s and say "Agent slow to start" on every re-run.
function Stop-Agent {
    Stop-ScheduledTask -TaskName "Homelab Agent" -ErrorAction SilentlyContinue
    $agentPy = Join-Path $Dir "agent.py"
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        ($_.CommandLine -and $_.CommandLine.ToLower().Contains($agentPy.ToLower()) -and
         $_.CommandLine -match 'agent\.py"?(\s+--log\s.*)?\s*$') -or
        ($_.ExecutablePath -and $_.ExecutablePath -eq (Join-Path $Dir "cloudflared.exe") -and
         -not ($_.CommandLine -and $_.CommandLine.Contains("127.0.0.1:8792")))   # not the Homelab Tunnel's
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 40; $i++) {
        $listening = Get-NetTCPConnection -LocalPort 8791 -State Listen -ErrorAction SilentlyContinue
        $state = (Get-ScheduledTask -TaskName "Homelab Agent" -ErrorAction SilentlyContinue).State
        if (-not $listening -and $state -ne "Running") { return }
        Start-Sleep -Milliseconds 500
    }
}
# Start the task and wait until the agent answers (up to $Seconds).
function Start-Agent([int]$Seconds = 120) {
    Start-ScheduledTask -TaskName "Homelab Agent" -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt $Seconds; $i++) {
        try { Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:8791/lan/hello" -TimeoutSec 2 | Out-Null; return $true } catch { }
        Start-Sleep 1
    }
    return $false
}
# The last lines of the agent's log, to show WHY it didn't start.
function Show-AgentLog {
    $log = Join-Path $Dir "agent.log"
    if (Test-Path $log) {
        Write-Host "  Last lines of $log :" -ForegroundColor Yellow
        Get-Content $log -Tail 15 | ForEach-Object { Write-Host "    $_" }
    }
}
# restic.exe beside the agent (optional, backups), from restic's own release.
function Get-Restic($dir) {
    $v = "0.17.3"
    $zip = Join-Path $env:TEMP "homelab-restic.zip"
    $out = Join-Path $env:TEMP "homelab-restic"
    Invoke-WebRequest -UseBasicParsing "https://github.com/restic/restic/releases/download/v$v/restic_${v}_windows_amd64.zip" -OutFile $zip
    Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
    Expand-Archive -Force $zip $out
    $exe = Get-ChildItem -Recurse -Path $out -Filter "restic*.exe" | Select-Object -First 1
    if (-not $exe) { throw "restic.exe not found in the download" }
    Copy-Item -Force $exe.FullName (Join-Path $dir "restic.exe")
    Remove-Item -Recurse -Force $out, $zip -ErrorAction SilentlyContinue
}
# ffmpeg.exe + ffprobe.exe beside the agent, from the gyan.dev "essentials" build (optional, videos).
function Get-Ffmpeg($dir) {
    $zip = Join-Path $env:TEMP "homelab-ffmpeg.zip"
    $out = Join-Path $env:TEMP "homelab-ffmpeg"
    Invoke-WebRequest -UseBasicParsing "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zip
    Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
    Expand-Archive -Force $zip $out
    foreach ($exe in "ffmpeg.exe", "ffprobe.exe") {
        $found = Get-ChildItem -Recurse -Path $out -Filter $exe | Select-Object -First 1
        if (-not $found) { throw "$exe not found in the download" }
        Copy-Item -Force $found.FullName (Join-Path $dir $exe)
    }
    Remove-Item -Recurse -Force $out, $zip -ErrorAction SilentlyContinue
}
# Ollama (optional, local AI): a small LLM that runs fully on this PC, no cloud involved, for the book
# reader's "smart reading plan" and future local-AI features (Pillar A). Models can be several GB, so
# this installs onto whichever local drive has the most free space - if that isn't C:, nothing from
# Ollama (app or models) touches the system drive - and refuses outright if nothing has at least 3 GB
# free. After installing, pulls a small default model (llama3.2:3b, ~2 GB) only if that still leaves
# at least 3 GB free afterwards; otherwise leaves Ollama installed but un-pulled, with instructions.
function Install-Ollama {
    if (Get-Command ollama -ErrorAction SilentlyContinue) { Ok "Ollama already installed"; return }
    $best = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Free -gt 0 } | Sort-Object Free -Descending | Select-Object -First 1
    if (-not $best -or $best.Free -lt 3GB) { Warn "not enough free disk space anywhere (need at least 3 GB) - skipping Ollama"; return }
    $installDir = Join-Path "$($best.Name):\" "Ollama"
    & $winget install -e --id Ollama.Ollama --source winget --silent --accept-package-agreements --accept-source-agreements --location $installDir | Out-Host
    RefreshPath
    if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) { throw "ollama.exe not found on PATH after install" }
    if ($best.Name -ne "C") {
        $modelsDir = Join-Path $installDir "models"
        New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
        [Environment]::SetEnvironmentVariable("OLLAMA_MODELS", $modelsDir, "Machine")
        $env:OLLAMA_MODELS = $modelsDir
    }
    $freeNow = (Get-PSDrive -Name $best.Name).Free
    if ($freeNow -ge 5GB) {
        try {
            & ollama pull llama3.2:3b | Out-Host
            Ok "Ollama + llama3.2:3b installed (local AI)"
        } catch { Warn "Ollama installed, but pulling the default model failed - try 'ollama pull llama3.2:3b' by hand" }
    } else {
        Ok "Ollama installed (local AI) - not enough free room to also pull a model yet; run 'ollama pull llama3.2:3b' once you free some space"
    }
}
# Ensure a WORKING cloudflared.exe at $dest (re-downloads if missing OR broken; retries for flaky nets).
function Get-Cloudflared($dest) {
    $url = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
    for ($a = 0; $a -lt 3; $a++) {
        if (Test-Exe $dest) { return $true }
        try {
            Remove-Item $dest -Force -ErrorAction SilentlyContinue
            Invoke-WebRequest -UseBasicParsing $url -OutFile $dest
        } catch { Start-Sleep 2 }
    }
    return (Test-Exe $dest)
}
# Set or replace a top-level TOML key (handles a commented-out placeholder too).
function Set-TomlKey($cfg, $key, $value) {
    $content = Get-Content $cfg
    $re = "^\s*#?\s*" + [regex]::Escape($key) + "\s*="
    $line = "$key = $value"
    if ($content | Select-String -Pattern $re -Quiet) {
        ($content | ForEach-Object { if ($_ -match $re) { $line } else { $_ } }) | Set-Content $cfg -Encoding ASCII
    } else {
        $out = New-Object System.Collections.ArrayList; $done = $false
        foreach ($l in $content) {
            if (-not $done -and $l -match '^\s*\[') { [void]$out.Add($line); $done = $true }
            [void]$out.Add($l)
        }
        if (-not $done) { [void]$out.Add($line) }
        $out | Set-Content $cfg -Encoding ASCII
    }
}

# The Claude-watch bridge normally runs by hand in WSL (./claude-watch.sh). Nothing starts it again
# after a reboot, and the agent itself can't: it runs as SYSTEM here (same as the "Homelab Agent"
# task below), and SYSTEM cannot launch WSL at all - confirmed, not a guess. Only a Scheduled Task
# running as the signed-in user's own session can. This registers one: once at logon, then a
# self-heal recheck every 5 minutes (./claude-watch.sh's default "start" just prints the address if
# already running, so re-running it on a timer is safe).
function Register-ClaudeWatchTask {
    if (Get-ScheduledTask -TaskName "Claude Watch Bridge" -ErrorAction SilentlyContinue) {
        Ok "Claude Watch Bridge auto-start is already set up."
        return
    }
    if (-not ((Ask "    Start the Claude Watch bridge automatically at logon, and self-heal it if it dies? [Y/n]") -notmatch '^[Nn]')) { return }
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) { Warn "WSL isn't installed here - skipping auto-start."; return }
    $distros = (& wsl.exe -l -q 2>$null) | Where-Object { $_ -and $_.Trim() }
    $distro = if ($distros.Count -eq 1) { $distros[0].Trim() } else { Ask "      WSL distro name (Enter = $($distros | Select-Object -First 1))" }
    if (-not $distro) { $distro = ($distros | Select-Object -First 1) }
    if (-not $distro) { Warn "No WSL distro found - skipping auto-start."; return }
    $wslUser = Ask "      The WSL user that runs claude-watch.sh (Enter = $env:USERNAME)"
    if (-not $wslUser) { $wslUser = $env:USERNAME }
    $scriptDir = Ask "      Folder with claude-watch.sh, as WSL sees it (e.g. /home/you/claude-watch or /mnt/c/...)"
    if (-not $scriptDir) { Warn "No folder given - skipping auto-start (re-run this installer to set it up later)."; return }
    $escaped = $scriptDir -replace "'", "'\\''"
    $cmd = "cd '$escaped' && ./claude-watch.sh start >> claude-watch-task.log 2>&1"
    $action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument "-d $distro -u $wslUser -- bash -lc `"$cmd`""
    $logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:COMPUTERNAME\$env:USERNAME"
    $healTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
    $principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    $taskSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
    try {
        Register-ScheduledTask -TaskName "Claude Watch Bridge" -Action $action -Trigger @($logonTrigger, $healTrigger) `
            -Principal $principal -Settings $taskSettings `
            -Description "Starts/self-heals the Claude Watch bridge in WSL. Set up by the Homelab installer." -ErrorAction Stop | Out-Null
        Start-ScheduledTask -TaskName "Claude Watch Bridge" -ErrorAction SilentlyContinue
        Ok "Claude Watch Bridge will now start at logon and self-heal every 5 minutes."
    } catch {
        Warn "Couldn't register the Claude Watch auto-start task: $($_.Exception.Message)"
    }
}

# Library folders for the Movies / Music / Books features: created and named in config.toml, so they work right after
# the install (drop files in, tap Rescan in the app). Never overwrites a [library] you already set up.
function Ensure-Library($cfg) {
    if (Select-String -Path $cfg -Pattern '^\s*\[library\]' -Quiet) { Ok "Library folders already set in config.toml"; return }
    $home_ = $env:USERPROFILE; if (-not $home_ -or $home_ -like "*systemprofile*") { $home_ = [Environment]::GetFolderPath("CommonDocuments") }
    $dirs = [ordered]@{ movies = (Join-Path $home_ "Movies"); music = (Join-Path $home_ "Music"); books = (Join-Path $home_ "Books") }
    foreach ($d in $dirs.Values) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
    $lines = @("", "# Movies, music and books for the apps: put files in these folders, then tap Rescan in the app.", "[library]")
    foreach ($k in $dirs.Keys) { $lines += ("{0} = [`"{1}`"]" -f $k, ($dirs[$k] -replace '\\', '/')) }
    Add-Content -Path $cfg -Value $lines -Encoding ASCII
    Ok "Library folders ready: $($dirs.Values -join ', ')"
}
function Add-MachinePath($dir) {
    if (-not (Test-Path $dir)) { return }
    $cur = [Environment]::GetEnvironmentVariable("Path", "Machine")
    if (($cur -split ';') -notcontains $dir) { [Environment]::SetEnvironmentVariable("Path", "$cur;$dir", "Machine"); $env:Path += ";$dir" }
}
# Tools the book reader uses to open rar / cbr / 7z comics (7-Zip) and djvu books (DjVuLibre): installed if missing.
function Ensure-BookTools {
    if (-not (Test-Path "C:\Program Files\7-Zip\7z.exe") -and -not (Get-Command 7z -ErrorAction SilentlyContinue)) {
        try { WingetInstall "7zip.7zip"; Ok "7-Zip installed (rar / cbr comics)" } catch { Warn "Could not install 7-Zip (optional, rar comics): $($_.Exception.Message)" }
    }
    Add-MachinePath "C:\Program Files\7-Zip"
    $dj = @("C:\Program Files (x86)\DjVuLibre", "C:\Program Files\DjVuLibre") | Where-Object { Test-Path (Join-Path $_ "ddjvu.exe") } | Select-Object -First 1
    if (-not $dj -and -not (Get-Command ddjvu -ErrorAction SilentlyContinue)) {
        try { WingetInstall "DjVuLibre.DjVuLibre"; Ok "DjVuLibre installed (djvu books)" } catch { Warn "Could not install DjVuLibre (optional, djvu books): $($_.Exception.Message)" }
        $dj = @("C:\Program Files (x86)\DjVuLibre", "C:\Program Files\DjVuLibre") | Where-Object { Test-Path (Join-Path $_ "ddjvu.exe") } | Select-Object -First 1
    }
    if ($dj) { Add-MachinePath $dj }
}
# Interactive on/off for the optional features, so everything is easy to enable at install time.
function Configure-Features($cfg) {
    Step "Optional features (turn on what you want)"

    # Instant push alerts (F1): this PC is its own push server; the phone's ntfy app connects to it.
    $on = (Ask "  Instant push alerts on the phone, without Google (your phone's ntfy app connects to this PC)? [Y/n]") -notmatch '^[Nn]'
    Set-TomlKey $cfg "push" ($(if ($on) { "true" } else { "false" }))

    # Backups (F2) run restic, a separate program (about 25 MB).
    if (-not (Test-Path (Join-Path $Dir "restic.exe")) -and -not (Get-Command restic -ErrorAction SilentlyContinue)) {
        $script:wantRestic = (Ask "  Backups of folders and the cloud, to a USB drive or online (downloads restic, about 25 MB)? [y/N]") -match '^[Yy]'
    }

    # Videos in the gallery: thumbnails and converting need ffmpeg (I13).
    if (-not (Test-Path (Join-Path $Dir "ffmpeg.exe")) -and -not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
        $script:wantFfmpeg = (Ask "  Video thumbnails and converting in the gallery (downloads ffmpeg, about 100 MB)? [y/N]") -match '^[Yy]'
    }

    # Local AI (owner request, 2026-11-09): a small LLM, fully on this PC, for the book reader's
    # "smart reading plan" and future local-AI features (Pillar A). Off by default (models run a
    # few GB) - picks whichever drive has the most room, see Install-Ollama above.
    if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
        $script:wantOllama = (Ask "  Local AI model for smarter audiobook reading plans and future local-AI features (downloads Ollama, picks your drive with the most free space)? [y/N]") -match '^[Yy]'
    }

    # Browser web UI: a password-protected page (over the tunnel) to control this PC + chat with Claude.
    Write-Host "  Browser web UI: open the tunnel address in any browser and sign in to control this PC."
    if ((Ask "  Set a web UI password now (blank = leave the browser UI off)? [y/N]") -match '^[Yy]') {
        $wp = Ask "    Web UI password"
        if ($wp) {
            Set-TomlKey $cfg "web_password" "`"$wp`""
            # The admin account's name (owner request: "custom admin account name"); Enter keeps "admin".
            do {
                $wu = (Ask "    Admin username for the sign-in (Enter = admin)").Trim()
                $okName = (-not $wu) -or ($wu -match '^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$')
                if (-not $okName) { Write-Host "    Use 1-32 letters, digits, '.', '-' or '_' (starting with a letter or digit)." }
            } while (-not $okName)
            if ($wu) { Set-TomlKey $cfg "web_user" "`"$wu`"" }
            $shown = if ($wu) { $wu } else { "admin" }
            Ok "Web UI enabled - sign in as '$shown'"
        }
        else { Set-TomlKey $cfg "web_password" "`"`"" }
    }

    # Strict security: only phones/watches holding their OWN key (handed out at pairing) may connect;
    # the shared token stops working over the network, and lockdown is enforced.
    Write-Host "  Strict security: only devices paired with their own key can connect, and lockdown is enforced."
    if ($script:freshInstall) {
        $on = (Ask "  Turn strict security on (recommended for a new install)? [Y/n]") -notmatch '^[Nn]'
    } else {
        Write-Host "  (Phones/watches get their own key automatically the first time the new app connects;"
        Write-Host "   turn this on after they have all connected once, or pair them again afterwards.)"
        $on = (Ask "  Turn strict security on? [y/N]") -match '^[Yy]'
    }
    Set-TomlKey $cfg "security_enforce" ($(if ($on) { "true" } else { "false" }))
    if ($on) { Ok "Strict security ON" } else { Write-Host "  Strict security off (turn on later by re-running this installer)." }

    # Ask Claude: either Claude Code on THIS PC, or a bridge to a Claude-watch bridge (e.g. Claude Code
    # in WSL) so the watch's own sessions show up. The two are independent; the bridge is kept if set.
    if (Get-Command claude -ErrorAction SilentlyContinue) {
        $on = (Ask "  Enable 'Ask Claude' using Claude Code on this PC? [Y/n]") -notmatch '^[Nn]'
        Set-TomlKey $cfg "claude" ($(if ($on) { "true" } else { "false" }))
        if ($on) { Ok "Ask Claude enabled (local Claude Code)" }
    } else {
        Set-TomlKey $cfg "claude" "false"
        Write-Host "  Ask Claude (local): Claude Code isn't installed here (get it at https://claude.com/claude-code)."
    }
    # Bridge path (same Claude Code sessions as the watch app). Reported if already set, offered if not.
    if (Select-String -Path $cfg -Pattern '^\s*claude_bridge\s*=\s*"\S' -Quiet) {
        Ok "Ask Claude is ON via the Claude-watch bridge (same sessions as the watch)."
    } elseif ((Ask "  Use 'Ask Claude' via a Claude-watch bridge (e.g. Claude Code running in WSL)? [y/N]") -match '^[Yy]') {
        $burl = Ask "    Bridge URL reachable from Windows (Enter = http://127.0.0.1:8789)"
        if (-not $burl) { $burl = "http://127.0.0.1:8789" }
        $btok = Ask "    Bridge token (from the bridge's config.toml)"
        Set-TomlKey $cfg "claude_bridge" "`"$burl`""
        Set-TomlKey $cfg "claude_bridge_token" "`"$btok`""
        Ok "Ask Claude via bridge enabled ($burl). The bridge must be reachable from Windows (e.g. a netsh portproxy to WSL)."
        if ($burl -match '^https?://(127\.0\.0\.1|localhost)') { Register-ClaudeWatchTask }
    } elseif ((Select-String -Path $cfg -Pattern '^\s*claude_bridge\s*=\s*"https?://(127\.0\.0\.1|localhost)' -Quiet) -and
              -not (Get-ScheduledTask -TaskName "Claude Watch Bridge" -ErrorAction SilentlyContinue)) {
        # Bridge was already configured (a prior install), pointed at this same PC, but nothing starts it on its own yet.
        Register-ClaudeWatchTask
    }

    # Steam friends + library.
    if ((Ask "  Set up Steam (friends online + game library)? [y/N]") -match '^[Yy]') {
        $sk = Ask "    Steam API key (get one at https://steamcommunity.com/dev/apikey)"
        $sid = Ask "    Your SteamID64 (17 digits; find it at https://steamid.io)"
        Set-TomlKey $cfg "steam_api_key" "`"$sk`""
        Set-TomlKey $cfg "steam_id" "`"$sid`""
        Ok "Steam configured"
    }

    # Backups to watch (alert when the newest file gets too old).
    if ((Ask "  Watch a backup folder (alert if it gets too old)? [y/N]") -match '^[Yy]') {
        do {
            $bn = Ask "    A name (e.g. Photos)"
            $bp = Ask "    Folder to watch (e.g. D:\Backups\Photos)"
            $bh = Ask "    Alert if the newest file is older than N hours (e.g. 26)"
            Add-Content $cfg -Value ("`n[[backups]]`nname = `"$bn`"`npath = '$bp'`nmax_age_hours = $bh") -Encoding ASCII
            Ok "watching backup: $bn"
        } while ((Ask "    Add another backup? [y/N]") -match '^[Yy]')
    }

    # Buttons / actions (run a command from the watch or phone).
    if ((Ask "  Add a button that runs a command from the watch? [y/N]") -match '^[Yy]') {
        do {
            $an = Ask "    Button name (e.g. Open Steam Big Picture)"
            $ar = Ask "    PowerShell command (e.g. Start-Process steam://open/bigpicture)"
            Add-Content $cfg -Value ("`n[[actions]]`nname = `"$an`"`nrun = '$ar'") -Encoding ASCII
            Ok "added button: $an"
        } while ((Ask "    Add another button? [y/N]") -match '^[Yy]')
    }
    Write-Host "  (Windows services aren't watched - that's a Linux/systemd feature.)"
}
# Choose how this PC is reached away from home. Used on a fresh install AND offered again on a re-run,
# so a quick tunnel can be upgraded to a permanent address (named Cloudflare tunnel / Tailscale) later
# without hand-editing config.toml. Set-TomlKey replaces the keys in place, so re-running is safe.
function Configure-Tunnel($cfg) {
    Write-Host ""
    Write-Host "  Access away from home:"
    Write-Host "    1) Home Wi-Fi only"
    Write-Host "    2) Your own permanent domain via a Cloudflare named tunnel"
    Write-Host "    3) Tailscale (a fixed https://...ts.net address)"
    Write-Host "    4) Free Cloudflare quick tunnel (address changes on restart)"
    switch (Ask "  Choose [1-4] (Enter = keep current)") {
        "2" {
            $domain = Ask "  Your domain (e.g. homelab.example.com)"
            $ttoken = Ask "  Cloudflare tunnel token (eyJ...)"
            $domain = $domain -replace '^https://', '' -replace '/$', ''
            Set-TomlKey $cfg "tunnel" '"named"'
            Set-TomlKey $cfg "tunnel_token" "`"$ttoken`""
            Set-TomlKey $cfg "public_url" "`"https://$domain`""
            Ok "permanent address: https://$domain"
        }
        "3" {
            $ts = (Ask "  Your Tailscale HTTPS address (https://...ts.net)") -replace '/$', ''
            Set-TomlKey $cfg "tunnel" "`"$ts`""
            Ok "Tailscale address: $ts"
        }
        "4" {
            Set-TomlKey $cfg "tunnel" '"quick"'
            Ok "quick tunnel (free; the address changes on restart - find the current one in $Dir\tunnel-url.txt)"
        }
        "1" {
            Set-TomlKey $cfg "tunnel" '"none"'
            Ok "home Wi-Fi only"
        }
        default { Write-Host "  (kept the current setting)" }
    }
}
# Find a working Python without crashing when 'py'/'python' are absent.
function FindPython {
    $tries = @(
        @("py", "-3", "-c", "import sys; print(sys.executable)"),
        @("python", "-c", "import sys; print(sys.executable)"),
        @("python3", "-c", "import sys; print(sys.executable)")
    )
    foreach ($t in $tries) {
        try {
            $exe = & $t[0] $t[1..($t.Count - 1)] 2>$null
            if ($exe -and (Test-Path $exe)) { return $exe }
        } catch { }
    }
    return $null
}

Step "1/6  Python and the agent"
$python = FindPython
if (-not $python) {
    Warn "Python not found - trying to install it with winget..."
    try { WingetInstall "Python.Python.3.12" } catch { Warn "winget could not install Python: $($_.Exception.Message)" }
    RefreshPath
    $python = FindPython
}
if (-not $python) {
    Write-Host ""
    Warn "Python 3.11+ is still not available (winget may be offline: error 0x80072ee7)."
    Write-Host "  Install Python manually, then re-run this script:"
    Write-Host "    1) Download from https://www.python.org/downloads/windows/ and tick 'Add python.exe to PATH'"
    Write-Host "       (or run: winget install -e --id Python.Python.3.12 --source winget)"
    Write-Host "    2) Close this window, open a new Administrator PowerShell, and run the script again."
    exit 1
}
Ok "Python: $python"
New-Item -ItemType Directory -Force -Path $Dir | Out-Null
# Every program file the agent needs (copied on install, re-checked by the self-check below).
$AgentFiles = @(
    "agent.py", "cli.py", "cli_admin.py", "server_config.py", "server_app.py", "host_monitor.py", "ask_claude.py",
    "routes_manager.py", "routes_cloud.py", "routes_modules.py", "routes_storage.py", "routes_ssh.py",
    "routes_terminal.py", "routes_find_watch.py", "routes_app_updates.py", "routes_status.py", "routes_web_ui.py", "routes_push.py", "push.py", "routes_backups.py", "backup.py",
    "jsonfile.py", "tunnel_guard.py", "panels.py", "routes_panels.py", "webui_extras.html", "seqshell.py", "sandbox.py", "routes_sandbox.py", "webui_sandbox.html", "lansock.py", "routes_lansock.py", "sync_dest.py", "routes_sync_dest.py", "tailscale.py", "routes_shares.py", "shares.py", "routes_library.py", "compute.py", "routes_compute.py", "session_guard.py", "metrics_store.py", "deps.py", "smart_forecast.py", "sentinel.py", "restore_sim.py", "extras.py", "routes_monitor.py", "integrations.py", "jellyfin.py", "dns_dash.py", "mqtt_client.py", "home.py", "localai.py", "stt.py", "assistant.py", "smart.py", "routes_home.py", "clipboard.py", "memos.py", "photo_index.py", "data_hub.py", "routes_data.py", "books_convert.py", "book_covers.py", "open_books.py", "custom_sites.py", "routes_chat.py", "chat_claude.py", "media_library.py", "drops.py", "routes_albums.py", "albums.py", "homeassistant.py", "routes_ring.py", "routes_alerts.py", "alert_rules.py",
    "apps.py", "locator.py", "library.py", "sshkeys.py", "secure.py", "access.py", "security.py", "storage.py",
    "profiles.py", "cloud.py", "scan.py", "modules.py", "media.py", "portable.py", "service.py", "terminal.py",
    "file_manager.py", "file_index.py", "routes_files.py", "torrents.py", "routes_torrents.py", "immich.py", "routes_immich.py",
    "paperless.py", "routes_paperless.py", "server_apps.py", "routes_services.py", "routes_adguard.py", "alert_dismiss.py",
    "download_sorter.py", "routes_downloads.py", "duplicates.py", "routes_duplicates.py", "whisper_run.py", "whisper_jobs.py", "book_align.py",
    "routes_whisper.py", "briefing.py", "routes_briefing.py", "routes_hass.py", "routes_jellyfin.py", "docs_rag.py", "routes_ask.py",
    "subtitles.py", "routes_subtitles.py",
    "server_update.py", "version.py", "video.py", "logs.py", "webui_server.py", "bridge_client.py", "webui_app.html", "webui_account.html", "webui_media.html", "webui_reader.html", "webui_chat.html", "webui_screen.html", "routes_screen.py", "screen.py", "vm.py", "routes_camera.py", "camera.py", "routes_dns.py", "dnsfilter.py", "routes_pages.py", "pages.py", "webui_notes.html", "annas.py", "webui_camera.html", "screen-setup.ps1", "screen-setup.sh",
    "pair.bat", "restart.bat", "account.bat", "update.bat", "homelab.bat",
    "requirements.txt", "config.example.toml", "uninstall-windows.ps1"
)
foreach ($f in $AgentFiles) {
    Copy-Item -Force (Join-Path $here $f) $Dir
}
# Bundled open-source libraries for the web player / book reader (vendor_*.js, .wasm, .css).
Get-ChildItem -Path $here -Filter "vendor_*" -File -ErrorAction SilentlyContinue | ForEach-Object { Copy-Item -Force $_.FullName $Dir }
# Newest phone / watch / Watch Finder apps, so paired devices can update themselves over the connection.
$apkSrc = Join-Path (Split-Path -Parent $here) "apks"
if (Test-Path $apkSrc) {
    New-Item -ItemType Directory -Force -Path "$Dir\apps" | Out-Null
    Copy-Item -Force (Join-Path $apkSrc "*.apk") "$Dir\apps"
    Ok "App updates ready for your devices ($Dir\apps)"
}
# The desktop app updates itself from apps\desktop (only changed files are fetched).
$deskSrc = Join-Path (Split-Path -Parent $here) "desktop"
if (Test-Path $deskSrc) {
    robocopy $deskSrc "$Dir\apps\desktop" /MIR /XD .venv __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
}
if (-not (Test-Path "$Dir\venv\Scripts\python.exe")) { & $python -m venv "$Dir\venv" }
& "$Dir\venv\Scripts\python.exe" -m pip install -q --upgrade pip
& "$Dir\venv\Scripts\python.exe" -m pip install -q -r "$Dir\requirements.txt"
# Load every library once now: Windows Defender scans each new DLL the first time it is loaded, which
# can take a minute - better here (visible) than while the installer waits for the agent to answer.
Write-Host "  Checking the Python libraries (the first time Windows scans them, this can take a minute)..."
Invoke-Native { & "$Dir\venv\Scripts\python.exe" -c "import fastapi, uvicorn, psutil, cryptography, numpy, PIL" 2>$null } | Out-Null
$config = "$Dir\config.toml"
$justCreated = $false
if (-not (Test-Path $config)) {
    $justCreated = $true
    $token = & "$Dir\venv\Scripts\python.exe" -c "import secrets; print(secrets.token_urlsafe(24))"
    # Top-level keys must come before any [[apps]] / [[actions]] tables.
    $text = "name = `"$env:COMPUTERNAME`"`nport = 8791`ntunnel = `"none`"`nsunshine = true`nclaude = false`nauto_apps = false`ntoken = `"$token`"`n`n"
    $text += "# Steam friends on the watch/phone: key from https://steamcommunity.com/dev/apikey`n# steam_api_key = `"`"`n# steam_id = `"7656119...`"`n`n"
    $text += "# Buttons on the watch / phone, run with PowerShell. Example:`n# [[actions]]`n# name = `"Open Steam Big Picture`"`n# run = `"Start-Process steam://open/bigpicture`"`n"
    Set-Content -Path $config -Value $text -Encoding ASCII
    if (-not $Tunnel) { Configure-Tunnel $config }
}
# A fresh install asks everything. A re-run keeps every setting and asks only about the tunnel (and,
# at the end, a new master code); -Features asks the optional-feature questions again.
$script:freshInstall = $justCreated
if ($justCreated -or $Features) {
    Configure-Features $config
}
if ($Tunnel) {
    Set-TomlKey $config "tunnel" "`"$($Tunnel.TrimEnd('/'))`""
    Ok "away from home: $Tunnel"
} elseif (-not $justCreated) {
    $curTunnel = (Select-String -Path $config -Pattern '^\s*tunnel\s*=' | Select-Object -First 1).Line.Trim()
    if ((Ask "`nChange how you reach this PC away from home? (now: $curTunnel) [y/N]") -match '^[Yy]') {
        Configure-Tunnel $config
    }
}
if ($WebPassword) {
    Set-TomlKey $config "web_password" "`"$($WebPassword -replace '\\', '\\' -replace '"', '\"')`""
    Ok "Web UI password set"
}
if ($WebUser) {
    Set-TomlKey $config "web_user" "`"$($WebUser -replace '\\', '\\' -replace '"', '\"')`""
    Ok "Web UI admin username: $WebUser"
}
# Library folders (movies, music, books) and the helper tools for them - the installer sets these up by itself.
Ensure-Library $config
Ensure-BookTools
# Only SYSTEM and Administrators may read the token.
# Well-known SIDs (locale-independent): S-1-5-18 = SYSTEM, S-1-5-32-544 = Administrators.
icacls $config /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" | Out-Null
Ok "Agent in $Dir"

# Easy pairing: a Start Menu + Desktop shortcut that runs pair.bat. To pair the watch, just type
# "pair" in the Start menu (or double-click the desktop icon) - no long command to remember.
$pairBat = Join-Path $Dir "pair.bat"
try {
    $ws = New-Object -ComObject WScript.Shell
    foreach ($lnkDir in @([Environment]::GetFolderPath("CommonStartMenu"), [Environment]::GetFolderPath("CommonDesktopDirectory"))) {
        if (-not $lnkDir) { continue }
        $lnk = $ws.CreateShortcut((Join-Path $lnkDir "Pair Homelab Watch.lnk"))
        $lnk.TargetPath = $pairBat
        $lnk.WorkingDirectory = $Dir
        $lnk.IconLocation = "shell32.dll,44"
        $lnk.Description = "Show the watch pairing words"
        $lnk.Save()
    }
    Ok "Pairing shortcut added (type 'pair' in the Start menu, or use the desktop 'Pair Homelab Watch' icon)"
} catch { Warn "Couldn't create the pairing shortcut (you can still run pair.bat in $Dir): $($_.Exception.Message)" }

# cloudflared, for access away from home over LTE (the agent runs it when tunnel is "quick"/"named").
# Dropped next to the agent so the SYSTEM scheduled task finds it regardless of PATH.
# Get-Cloudflared re-downloads if it's missing OR broken (a truncated download fails to run).
if (Get-Cloudflared "$Dir\cloudflared.exe") {
    Ok "cloudflared ready (tunnel for LTE access)"
} else {
    Warn "Could not get a working cloudflared (network?). Away-from-home (LTE) access needs it;"
    Warn "re-run with a stable internet connection. The watch still works on home Wi-Fi."
}

# smartmontools, for disk health (SMART) on the Drives screen.
if (-not (Test-Path "C:\Program Files\smartmontools\bin\smartctl.exe")) {
    try { WingetInstall "smartmontools.smartmontools"; Ok "smartmontools installed (disk health)" }
    catch { Warn "Could not install smartmontools (optional, disk health): $($_.Exception.Message)" }
} else {
    Ok "smartmontools already present"
}
if ($script:wantRestic) {
    try { Get-Restic $Dir; Ok "restic installed (backups)" }
    catch { Warn "Could not get restic (optional, backups): $($_.Exception.Message)" }
}
if ($script:wantFfmpeg) {
    try { Get-Ffmpeg $Dir; Ok "ffmpeg installed (video thumbnails and converting)" }
    catch { Warn "Could not get ffmpeg (optional, videos): $($_.Exception.Message)" }
}
if ($script:wantOllama) {
    try { Install-Ollama }
    catch { Warn "Could not install Ollama (optional, local AI): $($_.Exception.Message)" }
}

Step "2/6  Sunshine"
$sunshineExe = "C:\Program Files\Sunshine\sunshine.exe"
if (-not (Test-Path $sunshineExe)) {
    try { WingetInstall "LizardByte.Sunshine" } catch { Warn "winget could not install Sunshine (optional): $($_.Exception.Message)" }
}
$svc = Get-Service -Name SunshineService -ErrorAction SilentlyContinue
if ($svc) {
    Set-Service -Name SunshineService -StartupType Automatic
    if ($svc.Status -ne "Running") { Start-Service SunshineService }
    Ok "Sunshine service runs at boot"
} else {
    Warn "Sunshine's service wasn't found. Install Sunshine from https://app.lizardbyte.dev/Sunshine and re-run."
}

Step "3/6  Wake-on-LAN"
$nic = Get-NetAdapter -Physical | Where-Object { $_.Status -eq "Up" -and $_.MediaType -eq "802.3" } | Select-Object -First 1
if ($nic) {
    try { Set-NetAdapterPowerManagement -Name $nic.Name -WakeOnMagicPacket Enabled -ErrorAction Stop } catch { Warn "Couldn't set Wake on Magic Packet on $($nic.Name)" }
    foreach ($prop in "Wake on Magic Packet", "Wake on magic packet", "Shutdown Wake-On-Lan", "Shutdown Wake Up", "Wake from S5") {
        Set-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName $prop -DisplayValue "Enabled" -ErrorAction SilentlyContinue
    }
    Invoke-Native { powercfg /deviceenablewake "$($nic.InterfaceDescription)" 2>$null } | Out-Null
    if ($LASTEXITCODE -ne 0) { Warn "Windows didn't let this script turn on wake for $($nic.InterfaceDescription) (set it in Device Manager)" }
    # Fast Startup is a half-hibernate that ignores the wake-up packet when the PC is "off".
    Set-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power" -Name HiberbootEnabled -Value 0
    Ok "Wake-on-LAN on $($nic.Name) ($($nic.MacAddress)); Fast Startup off"
    Warn "Also enable Wake-on-LAN / 'Power on by PCI-E' in the BIOS/UEFI."
} else {
    Warn "No connected Ethernet adapter found: Wake-on-LAN needs a cable."
}

Step "4/6  Firewall"
$rule = "Homelab Agent"
Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $rule -Direction Inbound -Protocol TCP -LocalPort 8791 -Action Allow -Profile Private | Out-Null
Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq "Public" } | ForEach-Object {
    $answer = Ask "`"$($_.Name)`" is marked Public (blocks the watch). Is it your home network? Mark it Private? [y/N]"
    if ($answer -match '^[Yy]') { Set-NetConnectionProfile -InterfaceIndex $_.InterfaceIndex -NetworkCategory Private; Ok "$($_.Name) is Private" }
}
Ok "Port 8791 open on private networks"

Step "5/6  Startup task"
$task = "Homelab Agent"
# python.exe runs the agent directly (it writes agent.log itself), so ending the task really ends it.
$action = New-ScheduledTaskAction -Execute "$Dir\venv\Scripts\python.exe" -WorkingDirectory $Dir `
    -Argument "`"$Dir\agent.py`" --log `"$Dir\agent.log`""
# Priority 4 = normal (a task's default, 7, runs it slowly at below-normal CPU and disk priority).
# One instance only: the watchdog trigger below is ignored while the agent runs.
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew -Priority 4
# At every boot (before anyone logs in), plus a watchdog every 5 minutes that starts it again if it
# ever stopped (crash, killed) - so it is always back within minutes, after a restart too.
$triggers = @(
    (New-ScheduledTaskTrigger -AtStartup),
    (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5))
)
# The free quick tunnel runs as its own task, so restarting the agent keeps the same address. It runs
# `agent.py tunnel-service`, which starts cloudflared only while tunnel = "quick" (else it just exits).
$tunnelAction = New-ScheduledTaskAction -Execute "$Dir\venv\Scripts\python.exe" -WorkingDirectory $Dir `
    -Argument "`"$Dir\agent.py`" tunnel-service"
Register-ScheduledTask -TaskName "Homelab Tunnel" -Action $tunnelAction -Settings $settings -Trigger $triggers -Force `
    -Principal (New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest) | Out-Null
if ((Get-ScheduledTask -TaskName "Homelab Tunnel").State -ne "Running") { Start-ScheduledTask -TaskName "Homelab Tunnel" }
Register-ScheduledTask -TaskName $task -Action $action -Settings $settings -Trigger $triggers -Force `
    -Principal (New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest) | Out-Null
Stop-Agent
$up = Start-Agent 120
if ($up) { Ok "Agent running and starts with Windows (log: $Dir\agent.log)" }
else { Warn "The agent hasn't answered yet; the self-check below tries again."; Show-AgentLog }

# Start menu shortcut to restart the agent (asks for Administrator).
try {
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath("CommonStartMenu")) "Restart Homelab Server.lnk"))
    $lnk.TargetPath = Join-Path $Dir "restart.bat"
    $lnk.WorkingDirectory = $Dir
    $lnk.IconLocation = "shell32.dll,238"
    $lnk.Description = "Restart the Homelab agent"
    $lnk.Save()
    $lnk = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath("CommonStartMenu")) "Add Homelab Account.lnk"))
    $lnk.TargetPath = Join-Path $Dir "account.bat"
    $lnk.WorkingDirectory = $Dir
    $lnk.IconLocation = "shell32.dll,111"
    $lnk.Description = "Add or change Homelab accounts (private cloud + photos)"
    $lnk.Save()
    $lnk = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath("CommonStartMenu")) "Homelab Server Menu.lnk"))
    $lnk.TargetPath = Join-Path $Dir "homelab.bat"
    $lnk.WorkingDirectory = $Dir
    $lnk.IconLocation = "shell32.dll,21"
    $lnk.Description = "Everything you can do with the Homelab server, as a numbered menu"
    $lnk.Save()
    Ok "Shortcuts added: 'Homelab Server Menu', 'Restart Homelab Server' and 'Add Homelab Account' in the Start menu"
} catch { Warn "Couldn't create the Start menu shortcuts (homelab.bat, restart.bat and account.bat are in $Dir)" }

Step "Self-check and repair"
# Verifies every critical piece and repairs anything a mid-script stop left missing, so re-running
# the installer always recovers.
$problems = @()
$venvPy = "$Dir\venv\Scripts\python.exe"

# 1. Agent files present (re-copy any missing).
foreach ($f in $AgentFiles) {
    if (-not (Test-Path (Join-Path $Dir $f))) {
        try { Copy-Item -Force (Join-Path $here $f) $Dir; Ok "restored $f" } catch { $problems += "missing file $f" }
    }
}

# 2. venv + dependencies importable (tested against the copies in $Dir); reinstall if not.
if (-not (Test-Path $venvPy)) { try { & $python -m venv "$Dir\venv" } catch { $problems += "venv" } }
$check = "import sys; sys.path.insert(0, r'$Dir'); import fastapi, uvicorn, psutil, cryptography, access, portable, webui_server, bridge_client"
$depOk = $false
if (Test-Path $venvPy) {
    Invoke-Native { & $venvPy -c $check 2>$null }; if ($LASTEXITCODE -eq 0) { $depOk = $true }
    if (-not $depOk) {
        Warn "Repairing Python dependencies..."
        & $venvPy -m pip install -q --upgrade pip
        & $venvPy -m pip install -q -r "$Dir\requirements.txt"
        Invoke-Native { & $venvPy -c $check 2>$null }; if ($LASTEXITCODE -eq 0) { $depOk = $true }
    }
}
if ($depOk) { Ok "Python + dependencies OK" } else { $problems += "python dependencies" }

# 3. A WORKING cloudflared when a tunnel is configured (re-download if missing OR broken/truncated).
$tunnelLine = ""
if (Test-Path "$Dir\config.toml") { $tunnelLine = (Select-String -Path "$Dir\config.toml" -Pattern '^tunnel\s*=' | Select-Object -First 1).Line }
if ($tunnelLine -and $tunnelLine -notmatch '"none"') {
    if (Get-Cloudflared "$Dir\cloudflared.exe") { Ok "cloudflared OK" } else { $problems += "cloudflared (LTE tunnel)" }
}

# 4. Agent answering (re)start the task and wait.
if (-not $up) {
    Stop-Agent
    $up = Start-Agent 120
}
if (-not $up) { $problems += "agent not answering on 8791 (see $Dir\agent.log)"; Show-AgentLog }

if ($problems.Count -eq 0) {
    Ok "Self-check passed - everything is set up."
} else {
    Write-Host ""
    Warn ("Setup finished with issues: " + ($problems -join "; "))
    Write-Host "  Re-run this script (as Administrator) to retry - finished parts are skipped and the"
    Write-Host "  failed ones are repaired. Details in $Dir\agent.log."
}

$venvPy = "$Dir\venv\Scripts\python.exe"
if ($justCreated) {
    Step "Home password (optional - only for the portable 'pen')"
    Write-Host "The pen client needs a home password (plus your phone/watch approval). Skip if you won't use it."
    if ((Ask "Set a home password now? [y/N]") -match '^[Yy]') {
        Push-Location $Dir
        & $venvPy agent.py password
        Pop-Location
    } else {
        Write-Host "Set it later with:  & `"$venvPy`" `"$Dir\agent.py`" password"
    }
}

Step "Master control code (lockdown recovery)"
Push-Location $Dir
$hasMaster = (Invoke-Native { & $venvPy agent.py master 2>&1 } | Out-String) -match 'is set'
Pop-Location
$newMaster = -not $hasMaster
if ($hasMaster) {
    Write-Host "A master control code is already set, and it keeps working."
    $newMaster = (Ask "Make a NEW master control code? (the current one keeps working if you say no) [y/N]") -match '^[Yy]'
}
if ($newMaster) {
    Push-Location $Dir
    $masterOut = (Invoke-Native { & $venvPy agent.py master reset 2>&1 } | Out-String)
    Pop-Location
    # The running agent reads the new code at once (no restart needed).
    if ($masterOut -match '(\d{10,15})') {
        $code = $matches[1]
        Write-Host ""
        Write-Host "============================================================" -ForegroundColor Yellow
        Write-Host ("   MASTER CONTROL CODE:  " + $code) -ForegroundColor Yellow
        Write-Host "   WRITE THIS DOWN NOW. It ends 'lockdown mode' from the" -ForegroundColor Yellow
        Write-Host "   manager device. Make a new one any time with:" -ForegroundColor Yellow
        Write-Host "     `"$venvPy`" `"$Dir\agent.py`" master reset" -ForegroundColor Yellow
        Write-Host "============================================================" -ForegroundColor Yellow
        Write-Host ""
    } else {
        Warn "Couldn't read the master control code. Get one with:  `"$venvPy`" `"$Dir\agent.py`" master reset"
    }
} else {
    Ok "Kept the current master control code"
}

# A fresh install with no accounts yet offers the owner's own cloud account right away.
if ($justCreated -and -not $Unattended) {
    Push-Location $Dir
    $noAccounts = (Invoke-Native { & $venvPy agent.py profile list 2>&1 } | Out-String) -match 'No accounts yet'
    Pop-Location
    if ($noAccounts) {
        Step "Your cloud account"
        if ((Ask "Create your cloud account now (your own private cloud and photo backup)? [Y/n]") -notmatch '^[Nn]') {
            do { $acct = (Ask "  Account name (letters and numbers, e.g. anna)").Trim().ToLower() } while (-not $acct)
            $quota = (Ask "  Storage limit, e.g. 200GB (Enter = no limit)").Trim()
            $quotaArgs = @(); if ($quota) { $quotaArgs = @("--quota", $quota) }
            Push-Location $Dir
            & $venvPy agent.py profile add $acct cloud @quotaArgs
            Pop-Location
            if ($LASTEXITCODE -eq 0) { Ok "On the phone: Cloud -> Sign in -> $acct" }
            else { Warn "No account was made. Add one any time with the 'Add Homelab Account' shortcut." }
        }
    }
}

if (-not $justCreated) {
    Write-Host ""
    Write-Host "Your passwords, accounts and settings were kept. To change them later:"
    Write-Host "  - passwords:          & `"$venvPy`" `"$Dir\agent.py`" passwords   (web UI, pen, accounts, master code)"
    Write-Host "  - optional features:  run this installer again with -Features"
    Write-Host "  - accounts:           the 'Add Homelab Account' shortcut (or agent.py account)"
    Write-Host "  - everything else:    the 'Homelab Server Menu' shortcut (homelab.bat)"
    if ((Ask "Set new passwords now? [y/N]") -match '^[Yy]') {
        Push-Location $Dir
        & $venvPy agent.py passwords
        Pop-Location
    }
}

Step "PC screen sharing (optional)"
$screenDone = (Test-Path "$Dir\config.toml") -and ((Get-Content "$Dir\config.toml" -Raw) -match "(?m)^vnc_password") -and (Test-Path "$env:ProgramFiles\TightVNC\tvnserver.exe")
if ($screenDone) { Ok "PC screen sharing is already set up" }
elseif ((Ask "Set up PC screen sharing (installs TightVNC for this PC only)? [y/N]") -match '^[Yy]') {
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$Dir\screen-setup.ps1" -Dir $Dir
} else { Write-Host "(skipped - run screen-setup.ps1 as Administrator any time)" }

Step "Pair your watch / phone"
$showWords = $justCreated -or ((Ask "Show pairing words to add another phone/watch? [y/N]") -match '^[Yy]')
if (-not $showWords) {
    Write-Host "(skipped)"
} elseif ($up) {
    Push-Location $Dir
    & "$Dir\venv\Scripts\python.exe" agent.py pair
    Pop-Location
} else {
    Warn "Skipping pairing - the agent isn't answering yet. Fix the issues above (or re-run), then pair with:"
}
Write-Host "Pairing words any time:  & `"$Dir\venv\Scripts\python.exe`" `"$Dir\agent.py`" pair"
Write-Host ""
Write-Host "Sunshine first-time setup (once): open https://localhost:47990 , create a login, then in Moonlight"
Write-Host "add this PC and enter the PIN it shows. Moonlight's 'Steam Big Picture' entry starts Steam for you."
Write-Host ""
Ok "Done. You can CLOSE THIS WINDOW now - the Homelab Agent runs in the background as a scheduled task"
Write-Host "and starts automatically with Windows. Don't double-click agent.py to 'start' it (it's already"
Write-Host "running); use the commands above instead."
if ($problems.Count -gt 0) {
    Warn ("Not everything works yet: " + ($problems -join "; "))
    exit 1
}
