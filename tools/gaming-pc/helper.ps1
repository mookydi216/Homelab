# Homelab PC helper - runs on the gaming PC (Windows), started by the scheduled task "Homelab PC helper" at logon.
#
# Answers the Homelab server on the home network (port 8795, firewall: LAN only):
#   GET  /hello              no login: who am I, am I paired
#   POST /pair {code}        once, with the 6-digit code the installer showed -> a long token for the server
#   GET  /status             (token) idle time, GPU use, games, Sunshine, Moonlight stream, AI services
#   POST /sunshine/start     (token) start Sunshine
#   POST /sleep              (token) put the PC to sleep a few seconds later
#   GET  /files/roots        (token) read-only folders on this PC (fixed drives + user folders + optional files.json)
#   GET  /files/list|stat|folder|search|read   (token) browse / find / open those folders; read is raw bytes
#   POST /encode {input, upload, codec, quality, ten_bit, maxrate, ext}   (token, 1.3) one film encode on the RTX
#        (NVENC) in a separate process (encode-job.ps1); input/upload must be links on the server that asked
#   GET  /encode/<id>        (token) {state: encoding|uploading|done|failed, seconds, error}
#   POST /encode/<id>/cancel (token) stop it
#   POST /splat {input, upload, steps}  (token, 1.4) photos -> Gaussian splat: COLMAP (camera poses) + Brush (training on
#        the RTX) in a separate process (splat-job.ps1); input = frames.zip link, upload = splat.ply link on that server
#   GET  /splat/<id>         (token) {state: download|poses|training|uploading|done|failed, progress, error}
#   POST /splat/<id>/cancel  (token)
#
# Nothing here talks to the internet. Config + log: C:\ProgramData\HomelabPCHelper (Administrators only).

$ErrorActionPreference = 'Continue'
$Version = '1.5.0'
$Port = 8795
$Data = Join-Path $env:ProgramData 'HomelabPCHelper'
$ConfigPath = Join-Path $Data 'config.json'
$LogPath = Join-Path $Data 'helper.log'

function Log($msg) {
    try {
        if ((Test-Path $LogPath) -and (Get-Item $LogPath).Length -gt 1MB) { Move-Item $LogPath "$LogPath.old" -Force }
        Add-Content -Path $LogPath -Value ("{0}  {1}" -f (Get-Date -Format 's'), $msg)
    } catch { }
}

function Load-Config {
    if (Test-Path $ConfigPath) { return (Get-Content $ConfigPath -Raw | ConvertFrom-Json) }
    return [pscustomobject]@{ token = ''; code = ''; tries = 0; games = @() }
}

function Save-Config($c) { $c | ConvertTo-Json -Depth 5 | Set-Content -Path $ConfigPath -Encoding UTF8 }

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class HomelabIdle {
    [StructLayout(LayoutKind.Sequential)] struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
    public static double Seconds() {
        LASTINPUTINFO i = new LASTINPUTINFO(); i.cbSize = (uint)Marshal.SizeOf(i);
        if (!GetLastInputInfo(ref i)) return -1;
        return ((uint)Environment.TickCount - i.dwTime) / 1000.0;
    }
}
'@

function Port-Open([int]$p) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $t = $c.ConnectAsync('127.0.0.1', $p)
        return ($t.Wait(300) -and $c.Connected)
    } catch { return $false } finally { $c.Close() }
}

function Gpu-Info {
    $smi = 'nvidia-smi'
    if (-not (Get-Command $smi -ErrorAction SilentlyContinue)) {
        $alt = Join-Path $env:ProgramFiles 'NVIDIA Corporation\NVSMI\nvidia-smi.exe'
        if (Test-Path $alt) { $smi = $alt } else { return @{ gpu = $null; apps = @() } }
    }
    $gpu = $null
    try {
        $l = (& $smi --query-gpu=name,utilization.gpu,memory.used,memory.total,power.draw,temperature.gpu --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
        if ($l) {
            $f = $l.Split(',') | ForEach-Object { $_.Trim() }
            $gpu = @{ name = $f[0]; util = [double]$f[1]; mem_used = [double]$f[2]; mem_total = [double]$f[3]
                      power_w = $(if ($f[4] -match '^[\d.]+$') { [double]$f[4] } else { $null })
                      temp_c = $(if ($f.Count -gt 5 -and $f[5] -match '^[\d.]+$') { [double]$f[5] } else { $null }) }
        }
    } catch { }
    $apps = @()
    try {
        foreach ($l in (& $smi --query-compute-apps=process_name,used_memory --format=csv,noheader,nounits 2>$null)) {
            $f = $l.Split(',') | ForEach-Object { $_.Trim() }
            if ($f[0]) { $apps += @{ name = (Split-Path $f[0] -Leaf); mem = $f[1] } }
        }
    } catch { }
    return @{ gpu = $gpu; apps = $apps }
}

$GameDirs = @('\steamapps\common\', '\Epic Games\', '\GOG Galaxy\Games\', '\GOG Games\', '\XboxGames\', '\Riot Games\',
              '\Ubisoft Game Launcher\games\', '\EA Games\', '\Battle.net\', '\Origin Games\', '\Rockstar Games\')
$NotGames = @('steam', 'steamwebhelper', 'epicgameslauncher', 'unitycrashhandler64', 'unitycrashhandler32', 'crashreportclient',
              'easyanticheat', 'battle.net', 'agent', 'eabackgroundservice', 'eadesktop', 'riotclientservices', 'riotclientux',
              'upc', 'uplaywebcore', 'galaxyclient', 'socialclubhelper', 'launcher', 'rockstarservice', 'vc_redist.x64')

function Games($cfg) {
    $extra = @($cfg.games) | Where-Object { $_ } | ForEach-Object { $_.ToLower() -replace '\.exe$', '' }
    $out = @()
    foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) {
        $n = $p.ProcessName.ToLower()
        if ($NotGames -contains $n) { continue }
        $path = $null
        try { $path = $p.Path } catch { }
        $hit = $extra -contains $n
        if (-not $hit -and $path) { foreach ($d in $GameDirs) { if ($path.IndexOf($d, [StringComparison]::OrdinalIgnoreCase) -ge 0) { $hit = $true; break } } }
        if ($hit -and ($out -notcontains $p.ProcessName)) { $out += $p.ProcessName }
    }
    return $out
}

function Sunshine-State {
    $svc = Get-Service -Name 'SunshineService', 'sunshinesvc' -ErrorAction SilentlyContinue | Select-Object -First 1
    $exe = Join-Path $env:ProgramFiles 'Sunshine\sunshine.exe'
    $procs = @(Get-Process -Name 'sunshine' -ErrorAction SilentlyContinue)
    $streaming = $false
    foreach ($p in $procs) {
        # Sunshine opens its video/audio/control UDP ports (47998-48000) only while a Moonlight session runs
        if (Get-NetUDPEndpoint -OwningProcess $p.Id -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -ge 47998 -and $_.LocalPort -le 48000 }) { $streaming = $true }
    }
    return @{ installed = ([bool]$svc -or (Test-Path $exe)); running = ($procs.Count -gt 0); service = $(if ($svc) { "$($svc.Status)" } else { '' }); streaming = $streaming }
}

function Ollama-Loaded {
    try {
        $r = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/ps' -TimeoutSec 2
        return @($r.models | ForEach-Object { $_.name })
    } catch { return @() }
}

# 2026-11-22: CPU load and memory for the phone's Machines page (the GPU numbers come from nvidia-smi above).
function Sys-Info {
    $o = @{ cpu = $null; ram_used_gb = $null; ram_total_gb = $null }
    try { $o.cpu = [math]::Round(((Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average), 0) } catch { }
    try {
        $os = Get-CimInstance Win32_OperatingSystem
        $o.ram_total_gb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
        $o.ram_used_gb = [math]::Round(($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / 1MB, 1)
    } catch { }
    return $o
}

function Status($cfg) {
    $g = Gpu-Info
    $sys = Sys-Info
    $s = Sunshine-State
    $boot = $null
    try { $boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime } catch { }
    return @{
        version = $Version; name = $env:COMPUTERNAME; idle_s = [math]::Round([HomelabIdle]::Seconds())
        gpu = $g.gpu; gpu_apps = $g.apps; games = @(Games $cfg)
        cpu = $sys.cpu; ram_used_gb = $sys.ram_used_gb; ram_total_gb = $sys.ram_total_gb
        sunshine = @{ installed = $s.installed; running = $s.running; service = $s.service }; streaming = $s.streaming
        services = @{ ollama = (Port-Open 11434); whisper = (Port-Open 8000); immich_ml = (Port-Open 3003) }
        ollama_loaded = @(Ollama-Loaded)
        uptime_s = $(if ($boot) { [math]::Round(((Get-Date) - $boot).TotalSeconds) } else { $null })
    }
}

function Macs {
    $out = @()
    foreach ($a in (Get-NetAdapter -Physical -ErrorAction SilentlyContinue)) {
        $out += @{ name = $a.Name; mac = $a.MacAddress; wired = ($a.PhysicalMediaType -match '802\.3'); up = ($a.Status -eq 'Up') }
    }
    return ($out | Sort-Object { -[int]$_.wired }, { -[int]$_.up })
}

# ---- read-only file access for the phone's file manager (paired server only, home network only)
function Slug([string]$s) {
    $s = [string]$s
    return (($s.ToLower() -replace '[^a-z0-9]+', '-').Trim('-'))
}

function Truthy($v) {
    return (([string]$v).ToLower() -in @('1', 'true', 'yes'))
}

function IntOf($v, [int]$default) {
    $n = 0
    if ([int]::TryParse([string]$v, [ref]$n)) { return $n }
    return $default
}

function Unix-Time($t) {
    if (-not $t) { return [long]0 }
    $epoch = [datetime]::SpecifyKind([datetime]'1970-01-01 00:00:00', [DateTimeKind]::Utc)
    return [long][math]::Floor((([datetime]$t).ToUniversalTime() - $epoch).TotalSeconds)
}

function File-Roots {
    $out = New-Object System.Collections.ArrayList
    $seen = @{}
    $add = {
        param([string]$id, [string]$name, [string]$path, [string]$kind)
        if (-not $id -or -not $path -or $seen.ContainsKey($id)) { return }
        try { if (-not (Test-Path -LiteralPath $path -PathType Container)) { return } } catch { return }
        $total = $null; $free = $null
        try {
            $d = New-Object System.IO.DriveInfo -ArgumentList ([IO.Path]::GetPathRoot($path))
            if ($d.IsReady) { $total = [long]$d.TotalSize; $free = [long]$d.AvailableFreeSpace }
        } catch { }
        $seen[$id] = $true
        [void]$out.Add([pscustomobject]@{ id = $id; name = $name; path = $path; kind = $kind
                                          writable = $false; exists = $true; total = $total; free = $free })
    }

    foreach ($p in @(@('Desktop', 'Desktop'), @('Documents', 'MyDocuments'), @('Downloads', ''),
                     @('Pictures', 'MyPictures'), @('Music', 'MyMusic'), @('Videos', 'MyVideos'))) {
        $folder = if ($p[1]) { [Environment]::GetFolderPath($p[1]) } else { '' }
        if ($p[0] -eq 'Downloads' -and -not $folder) { $folder = Join-Path $env:USERPROFILE 'Downloads' }
        & $add $p[0] "$env:COMPUTERNAME · $($p[0])" $folder 'folder'
    }

    # Optional extra folders: C:\ProgramData\HomelabPCHelper\files.json = [{name, path}, ...].
    $customPath = Join-Path $Data 'files.json'
    if (Test-Path $customPath) {
        try {
            foreach ($r in (Get-Content $customPath -Raw | ConvertFrom-Json)) {
                if ($r.path) { & $add ("custom-" + (Slug ([string]$r.name))) ([string]$r.name) ([string]$r.path) 'folder' }
            }
        } catch { }
    }

    foreach ($d in (Get-PSDrive -PSProvider FileSystem -ErrorAction SilentlyContinue)) {
        $rootPath = [string]$d.Root
        if ($rootPath -match '^[A-Za-z]:\\$') {
            $letter = $rootPath.Substring(0, 1).ToLower()
            & $add ("drive-" + $letter) "$env:COMPUTERNAME ($($letter.ToUpper()):)" $rootPath 'drive'
        }
    }
    return @($out)
}

function File-Root([string]$id) {
    foreach ($r in (File-Roots)) { if ($r.id -ieq $id) { return $r } }
    return $null
}

function File-Path([string]$id, [string]$rel) {
    $root = File-Root $id
    if (-not $root) { throw 'no such folder on the gaming PC' }
    $rel = [string]$rel
    if ($rel.Contains([char]0)) { throw 'bad path' }
    $rel = $rel -replace '/', '\'
    if ([IO.Path]::IsPathRooted($rel) -or (($rel -split '\\') -contains '..')) { throw 'paths must stay inside the folder' }
    $base = [IO.Path]::GetFullPath($root.path).TrimEnd('\')
    $full = if ($rel) { [IO.Path]::GetFullPath((Join-Path $base $rel)) } else { $base }
    if (-not ($full -ieq $base -or $full.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase))) {
        throw 'paths must stay inside the folder'
    }
    return $full
}

function File-Kind([string]$name, [bool]$dir) {
    if ($dir) { return 'dir' }
    switch -Regex ($name.ToLower()) {
        '\.(jpg|jpeg|png|gif|webp|heic|heif|avif|bmp|tif|tiff|svg|ico)$' { return 'image' }
        '\.(mp3|flac|wav|m4a|m4b|aac|ogg|oga|opus|wma|aiff|alac)$' { return 'audio' }
        '\.(mp4|m4v|mov|mkv|avi|webm|wmv|flv|mpg|mpeg|ts|3gp)$' { return 'video' }
        '\.(pdf|epub|mobi|azw|azw3|fb2|djvu|cbz|cbr|txt|md|rtf|doc|docx|odt|xls|xlsx|ppt|pptx|csv|srt|vtt)$' { return 'document' }
        '\.(zip|7z|rar|tar|gz|tgz|bz2|xz|iso|img|dmg|torrent)$' { return 'archive' }
        '\.apk$' { return 'apk' }
        '\.(py|kt|kts|java|c|h|cpp|hpp|rs|go|js|ts|tsx|jsx|html|htm|css|json|toml|yaml|yml|xml|sh|ps1|bat|sql|gradle)$' { return 'code' }
    }
    return 'other'
}

function File-List([string]$id, [string]$rel, [string]$sort, [bool]$desc, [bool]$hidden, [string]$kind) {
    $full = File-Path $id $rel
    if (-not (Test-Path -LiteralPath $full -PathType Container)) { throw 'no such folder on the gaming PC' }
    $rows = New-Object System.Collections.ArrayList
    foreach ($e in (Get-ChildItem -LiteralPath $full -Force -ErrorAction Stop)) {
        if (-not $hidden -and $e.Name.StartsWith('.')) { continue }
        $k = File-Kind $e.Name ([bool]$e.PSIsContainer)
        if ($kind -and $kind -ne 'all' -and $k -ne $kind) { continue }
        $size = if ($e.PSIsContainer) { [long]0 } else { [long]$e.Length }
        [void]$rows.Add([pscustomobject]@{ name = $e.Name; dir = [bool]$e.PSIsContainer; size = $size
                                           mtime = (Unix-Time $e.LastWriteTime); kind = $k })
    }
    if ($sort -notin @('name', 'size', 'mtime')) { $sort = 'name' }
    $sorted = @($rows | Sort-Object -Property $sort -Descending:$desc)
    $sorted = @($sorted | Sort-Object -Property @{Expression = { if ($_.dir) { 0 } else { 1 } } })
    return @{ root = $id; path = $rel; entries = @($sorted | Select-Object -First 5000) }
}

function File-Stat([string]$id, [string]$rel) {
    $full = File-Path $id $rel
    if (-not (Test-Path -LiteralPath $full)) { throw 'no such file or folder on the gaming PC' }
    $item = Get-Item -LiteralPath $full -Force
    $k = File-Kind $item.Name ([bool]$item.PSIsContainer)
    $size = if ($item.PSIsContainer) { [long]0 } else { [long]$item.Length }
    return @{ name = $item.Name; dir = [bool]$item.PSIsContainer; size = $size; kind = $k
              mtime = (Unix-Time $item.LastWriteTime); path = $rel }
}

function File-Folder([string]$id, [string]$rel) {
    $full = File-Path $id $rel
    if (-not (Test-Path -LiteralPath $full)) { throw 'no such file or folder on the gaming PC' }
    $item = Get-Item -LiteralPath $full -Force
    $size = [long]0; $files = 0; $dirs = 0; $latest = $item.LastWriteTime
    if ($item.PSIsContainer) {
        $allFiles = @(Get-ChildItem -LiteralPath $full -Recurse -File -Force -ErrorAction SilentlyContinue)
        $files = $allFiles.Count
        $dirs = @(Get-ChildItem -LiteralPath $full -Recurse -Directory -Force -ErrorAction SilentlyContinue).Count
        $size = [long](($allFiles | Measure-Object -Property Length -Sum).Sum)
        foreach ($f in $allFiles) { if ($f.LastWriteTime -gt $latest) { $latest = $f.LastWriteTime } }
    } else { $size = [long]$item.Length }
    return @{ name = $item.Name; dir = [bool]$item.PSIsContainer; size = $size; files = $files; dirs = $dirs
              mtime = (Unix-Time $latest); path = $rel }
}

function File-Search([string]$ids, [string]$rel, [string]$q, [string]$kind, [int]$limit, [int]$offset) {
    $q = ([string]$q) -replace '[\\*?\[\]]', ''
    $rows = New-Object System.Collections.ArrayList
    $take = $limit + $offset + 200
    foreach ($id in ($ids -split ',' | Where-Object { $_ })) {
        # One bad root (a disconnected drive, a broken junction, a file that vanishes mid-scan) must never
        # fail the whole search - skip it and carry on with the other folders.
        try {
            $base = File-Path $id $rel
            if (-not (Test-Path -LiteralPath $base -PathType Container)) { continue }
            $filter = if ($q) { "*$q*" } else { '*' }
            $found = @(Get-ChildItem -LiteralPath $base -Recurse -File -Filter $filter -Force -ErrorAction SilentlyContinue |
                       Select-Object -First $take)
            foreach ($e in $found) {
                try {
                    $k = File-Kind $e.Name $false
                    if ($kind -and $kind -ne 'all' -and $k -ne $kind) { continue }
                    $rp = $e.FullName.Substring($base.Length).TrimStart('\').Replace('\', '/')
                    [void]$rows.Add([pscustomobject]@{ root = $id; path = $rp; name = $e.Name; dir = $false
                                                       size = [long]$e.Length; mtime = (Unix-Time $e.LastWriteTime); kind = $k })
                } catch { continue }
            }
        } catch { Log "search skipped root '$id': $_"; continue }
    }
    $sorted = @($rows | Sort-Object -Property mtime -Descending)
    return @{ q = $q; total = $sorted.Count; offset = $offset; results = @($sorted | Select-Object -Skip $offset -First $limit)
              indexed_at = (Unix-Time (Get-Date)) }
}

function Start-Sunshine {
    $svc = Get-Service -Name 'SunshineService', 'sunshinesvc' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($svc) {
        if ($svc.Status -ne 'Running') { Start-Service $svc.Name }
        return @{ ok = $true; how = 'service' }
    }
    $exe = Join-Path $env:ProgramFiles 'Sunshine\sunshine.exe'
    if (Test-Path $exe) {
        if (-not (Get-Process -Name 'sunshine' -ErrorAction SilentlyContinue)) { Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe) -WindowStyle Hidden }
        return @{ ok = $true; how = 'program' }
    }
    throw 'Sunshine is not installed'
}

function Private-Address($ip) {
    $b = $ip.GetAddressBytes()
    if ($ip.IsIPv4MappedToIPv6) { $b = $ip.MapToIPv4().GetAddressBytes() }
    if ($b.Length -ne 4) { return $ip.IsIPv6LinkLocal -or $ip.Equals([System.Net.IPAddress]::IPv6Loopback) }
    return ($b[0] -eq 10) -or ($b[0] -eq 127) -or ($b[0] -eq 192 -and $b[1] -eq 168) -or ($b[0] -eq 172 -and $b[1] -ge 16 -and $b[1] -le 31) -or ($b[0] -eq 100 -and $b[1] -ge 64 -and $b[1] -le 127)
}

function Reply($ctx, [int]$code, $obj) {
    $json = $obj | ConvertTo-Json -Depth 6 -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    $ctx.Response.StatusCode = $code
    $ctx.Response.ContentType = 'application/json'
    $ctx.Response.ContentLength64 = $bytes.Length
    $ctx.Response.OutputStream.Write($bytes, 0, $bytes.Length)
    $ctx.Response.OutputStream.Close()
}

function Reply-Bytes($ctx, [int]$code, [byte[]]$bytes, [string]$ctype = 'application/octet-stream', $headers = @{}) {
    $ctx.Response.StatusCode = $code
    $ctx.Response.ContentType = $ctype
    foreach ($k in $headers.Keys) { $ctx.Response.Headers[$k] = [string]$headers[$k] }
    $ctx.Response.ContentLength64 = $bytes.Length
    if ($bytes.Length -gt 0) { $ctx.Response.OutputStream.Write($bytes, 0, $bytes.Length) }
    $ctx.Response.OutputStream.Close()
}

function Same-Secret([string]$a, [string]$b) {
    if (-not $a -or -not $b -or $a.Length -ne $b.Length) { return $false }
    $d = 0
    for ($i = 0; $i -lt $a.Length; $i++) { $d = $d -bor ([int][char]$a[$i] -bxor [int][char]$b[$i]) }
    return $d -eq 0
}

# ---- film encodes on the GPU (1.3)
$EncodeRoot = Join-Path $Data 'encode'
function Find-Ffmpeg($cfg) {
    if ($cfg.ffmpeg -and (Test-Path -LiteralPath $cfg.ffmpeg)) { return [string]$cfg.ffmpeg }
    $c = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    $links = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links\ffmpeg.exe'
    if (Test-Path -LiteralPath $links) { return $links }
    $pkg = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages') -Filter ffmpeg.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pkg) { return $pkg.FullName }
    return ''
}
$script:EncodeOk = $null
# 2026-11-29: listing hevc_nvenc is not enough - ffmpeg 8.1+ lists it but refuses to encode on a driver older
# than 610 ("minimum required Nvidia driver"). A one-second 10-bit test encode decides. Success is kept; a
# failure is re-tested after 10 minutes, so a driver update or a different ffmpeg is picked up without a restart.
function Encode-Ready($cfg) {
    if ($script:EncodeOk -eq $true) { return $true }
    if ($script:EncodeCheckedAt -and ((Get-Date) - $script:EncodeCheckedAt).TotalMinutes -lt 10) { return [bool]$script:EncodeOk }
    $script:EncodeCheckedAt = Get-Date
    $script:EncodeOk = $false
    $script:EncodeError = ''
    $ff = Find-Ffmpeg $cfg
    if (-not $ff) { $script:EncodeError = 'ffmpeg not found'; return $false }
    $enc = & $ff -hide_banner -encoders 2>$null | Out-String
    if ($enc -notmatch 'hevc_nvenc') { $script:EncodeError = 'this ffmpeg has no hevc_nvenc'; return $false }
    $out = & $ff -hide_banner -loglevel error -f lavfi -i 'testsrc2=size=1280x720:rate=30' -t 1 -c:v hevc_nvenc -pix_fmt p010le -f null - 2>&1 | Out-String
    if ($LASTEXITCODE -eq 0) { $script:EncodeOk = $true }
    else {
        $lines = @($out.Trim() -split "`r?`n" | Where-Object { $_.Trim() })
        $why = @($lines | Where-Object { $_ -match 'nvenc @|driver|API|CUDA|No capable devices' }) | Select-Object -First 1
        $script:EncodeError = if ($why) { $why.Trim() } else { ($lines | Select-Object -Last 2) -join ' ' }
    }
    return [bool]$script:EncodeOk
}
function Encode-Running {
    if (-not (Test-Path -LiteralPath $EncodeRoot)) { return $null }
    foreach ($d in Get-ChildItem -LiteralPath $EncodeRoot -Directory -ErrorAction SilentlyContinue) {
        $st = Join-Path $d.FullName 'status.json'
        if (-not (Test-Path -LiteralPath $st)) { continue }
        try { $s = Get-Content -LiteralPath $st -Raw | ConvertFrom-Json } catch { continue }
        if (($s.state -eq 'encoding' -or $s.state -eq 'uploading') -and (Get-Process -Id ([int]$s.pid) -ErrorAction SilentlyContinue)) { return $d.Name }
    }
    return $null
}
function Link-Ok([string]$url, [string]$from, [string]$kind) {
    # Only links on the server that is asking, to its own media (/ui/m/) or upload (/ui/up/) tickets.
    return $url -match ('^http://' + [regex]::Escape($from) + ':\d{2,5}/ui/' + $kind + '/[A-Za-z0-9_-]{16,64}$')
}
function Start-Encode($cfg, $body, [string]$from) {
    if (-not (Encode-Ready $cfg)) { throw 'ffmpeg with NVENC is not installed on this PC (run the installer again)' }
    if (Encode-Running) { throw 'busy with another film' }
    if (-not (Link-Ok ([string]$body.input) $from 'm') -or -not (Link-Ok ([string]$body.upload) $from 'up')) { throw 'bad links' }
    $codec = if ([string]$body.codec -eq 'h264') { 'h264' } else { 'hevc' }
    $ext = [string]$body.ext; if ($ext -notin @('.mkv', '.mp4', '.m4v')) { $ext = '.mkv' }
    $q = IntOf $body.quality 24; if ($q -lt 15 -or $q -gt 40) { $q = 24 }
    $rate = [int64]0; [void][int64]::TryParse([string]$body.maxrate, [ref]$rate)
    if ($rate -lt 1000000 -or $rate -gt 80000000) { $rate = 16000000 }
    # old finished jobs: keep the last few for their status, drop the rest
    if (Test-Path -LiteralPath $EncodeRoot) {
        Get-ChildItem -LiteralPath $EncodeRoot -Directory | Sort-Object LastWriteTime -Descending | Select-Object -Skip 5 |
            ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    }
    $id = (New-Token).Substring(0, 12)
    $dir = Join-Path $EncodeRoot $id
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $job = @{ id = $id; input = [string]$body.input; upload = [string]$body.upload; codec = $codec; quality = $q
              ten_bit = (Truthy $body.ten_bit); maxrate = $rate; ext = $ext; ffmpeg = (Find-Ffmpeg $cfg) }
    $jobFile = Join-Path $dir 'job.json'
    ($job | ConvertTo-Json -Compress) | Set-Content -LiteralPath $jobFile -Encoding UTF8
    (@{ id = $id; state = 'encoding'; pid = 0 } | ConvertTo-Json -Compress) | Set-Content -LiteralPath (Join-Path $dir 'status.json') -Encoding UTF8
    $script = Join-Path $PSScriptRoot 'encode-job.ps1'
    $p = Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -PassThru -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$script`"", '-JobFile', "`"$jobFile`"")
    (@{ id = $id; state = 'encoding'; pid = $p.Id } | ConvertTo-Json -Compress) | Set-Content -LiteralPath (Join-Path $dir 'status.json') -Encoding UTF8
    Log "encode $id started for $from"
    return @{ job = $id }
}
function Encode-Status([string]$id) {
    if ($id -notmatch '^[0-9a-f]{12}$') { return $null }
    $st = Join-Path (Join-Path $EncodeRoot $id) 'status.json'
    if (-not (Test-Path -LiteralPath $st)) { return $null }
    $s = Get-Content -LiteralPath $st -Raw | ConvertFrom-Json
    if (($s.state -eq 'encoding' -or $s.state -eq 'uploading') -and [int]$s.pid -gt 0 -and -not (Get-Process -Id ([int]$s.pid) -ErrorAction SilentlyContinue)) {
        $s.state = 'failed'; $s | Add-Member -NotePropertyName error -NotePropertyValue 'the encode process ended unexpectedly' -Force
    }
    $prog = Join-Path (Join-Path $EncodeRoot $id) 'progress.txt'
    $secs = 0
    if (Test-Path -LiteralPath $prog) {
        $last = Select-String -LiteralPath $prog -Pattern '^out_time_us=(\d+)' -ErrorAction SilentlyContinue | Select-Object -Last 1
        if ($last) { $secs = [int]([int64]$last.Matches[0].Groups[1].Value / 1000000) }
    }
    return @{ id = $id; state = [string]$s.state; seconds = $secs; error = [string]$s.error; bytes = $s.bytes }
}

# ---- Gaussian splats (1.4, owner 2026-12-06). Needs COLMAP and Brush on this PC:
#   COLMAP: https://github.com/colmap/colmap/releases (the CUDA zip) -> C:\Tools\COLMAP  (COLMAP.bat inside)
#   Brush:  https://github.com/ArthurBrussee/brush/releases (Windows zip) -> C:\Tools\Brush (brush_app.exe inside)
#   or set "colmap" / "brush" (full paths) in C:\ProgramData\HomelabPCHelper\config.json.
$SplatRoot = Join-Path $Data 'splat'
$script:SplatError = ''
function Find-Tool($cfg, [string]$key, [string[]]$guesses) {
    $p = [string]$cfg.$key
    if ($p -and (Test-Path -LiteralPath $p)) { return $p }
    foreach ($g in $guesses) { if (Test-Path -LiteralPath $g) { return $g } }
    return $null
}
function Splat-Tools($cfg) {
    $colmap = Find-Tool $cfg 'colmap' @('C:\Tools\COLMAP\COLMAP.bat', 'C:\Program Files\COLMAP\COLMAP.bat', (Join-Path $Data 'colmap\COLMAP.bat'))
    $brush = Find-Tool $cfg 'brush' @('C:\Tools\Brush\brush_app.exe', 'C:\Program Files\Brush\brush_app.exe', (Join-Path $Data 'brush\brush_app.exe'))
    $script:SplatError = if (-not $colmap) { 'COLMAP is not installed (C:\Tools\COLMAP)' } elseif (-not $brush) { 'Brush is not installed (C:\Tools\Brush)' } else { '' }
    return @{ colmap = $colmap; brush = $brush }
}
function Splat-Running {
    if (-not (Test-Path -LiteralPath $SplatRoot)) { return $null }
    foreach ($d in Get-ChildItem -LiteralPath $SplatRoot -Directory -ErrorAction SilentlyContinue) {
        $st = Join-Path $d.FullName 'status.json'
        if (-not (Test-Path -LiteralPath $st)) { continue }
        try { $s = Get-Content -LiteralPath $st -Raw | ConvertFrom-Json } catch { continue }
        if ($s.state -in @('download', 'poses', 'training', 'uploading') -and (Get-Process -Id ([int]$s.pid) -ErrorAction SilentlyContinue)) { return $d.Name }
    }
    return $null
}
function Start-Splat($cfg, $body, [string]$from) {
    $t = Splat-Tools $cfg
    if ($script:SplatError) { throw $script:SplatError }
    if (Splat-Running) { throw 'busy with another splat' }
    if (Encode-Running) { throw 'busy with a film encode' }
    if (-not (Link-Ok ([string]$body.input) $from 'm') -or -not (Link-Ok ([string]$body.upload) $from 'up')) { throw 'bad links' }
    $steps = IntOf $body.steps 15000; if ($steps -lt 1000 -or $steps -gt 60000) { $steps = 15000 }
    if (Test-Path -LiteralPath $SplatRoot) {
        Get-ChildItem -LiteralPath $SplatRoot -Directory | Sort-Object LastWriteTime -Descending | Select-Object -Skip 3 |
            ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    }
    $id = (New-Token).Substring(0, 12)
    $dir = Join-Path $SplatRoot $id
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $job = @{ id = $id; input = [string]$body.input; upload = [string]$body.upload; steps = $steps; colmap = $t.colmap; brush = $t.brush }
    $jobFile = Join-Path $dir 'job.json'
    ($job | ConvertTo-Json -Compress) | Set-Content -LiteralPath $jobFile -Encoding UTF8
    (@{ id = $id; state = 'download'; pid = 0 } | ConvertTo-Json -Compress) | Set-Content -LiteralPath (Join-Path $dir 'status.json') -Encoding UTF8
    $script = Join-Path $PSScriptRoot 'splat-job.ps1'
    $p = Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -PassThru -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$script`"", '-JobFile', "`"$jobFile`"")
    (@{ id = $id; state = 'download'; pid = $p.Id } | ConvertTo-Json -Compress) | Set-Content -LiteralPath (Join-Path $dir 'status.json') -Encoding UTF8
    Log "splat $id started for $from"
    return @{ job = $id }
}
function Splat-Status([string]$id) {
    if ($id -notmatch '^[0-9a-f]{12}$') { return $null }
    $st = Join-Path (Join-Path $SplatRoot $id) 'status.json'
    if (-not (Test-Path -LiteralPath $st)) { return $null }
    $s = Get-Content -LiteralPath $st -Raw | ConvertFrom-Json
    if ($s.state -in @('download', 'poses', 'training', 'uploading') -and [int]$s.pid -gt 0 -and -not (Get-Process -Id ([int]$s.pid) -ErrorAction SilentlyContinue)) {
        $s.state = 'failed'; $s | Add-Member -NotePropertyName error -NotePropertyValue 'the splat process ended unexpectedly' -Force
    }
    return @{ id = $id; state = [string]$s.state; progress = [string]$s.progress; error = [string]$s.error }
}

function New-Token {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return (($bytes | ForEach-Object { $_.ToString('x2') }) -join '')
}

# ---- Steam (1.5): install a game the signed-in account owns, and say how far it is
function Steam-Root {
    foreach ($p in @((Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).SteamPath, "${env:ProgramFiles(x86)}\Steam")) {
        if ($p -and (Test-Path -LiteralPath (Join-Path $p 'steam.exe'))) { return ($p -replace '/', '\') }
    }
    throw 'Steam is not installed on the gaming PC'
}

function Steam-App([string]$appid) {
    if ($appid -notmatch '^\d{1,10}$') { throw 'bad Steam number' }
    $root = Steam-Root
    $libs = @($root)
    $vdf = Join-Path $root 'steamapps\libraryfolders.vdf'
    if (Test-Path -LiteralPath $vdf) {
        foreach ($m in [regex]::Matches((Get-Content -LiteralPath $vdf -Raw), '"path"\s+"([^"]+)"')) { $libs += $m.Groups[1].Value.Replace('\\', '\') }
    }
    foreach ($l in ($libs | Select-Object -Unique)) {
        $acf = "$l\steamapps\appmanifest_$appid.acf"
        if (-not (Test-Path -LiteralPath $acf)) { continue }
        $t = Get-Content -LiteralPath $acf -Raw
        $n = @{}
        foreach ($k in 'StateFlags', 'BytesToDownload', 'BytesDownloaded') { $n[$k] = [long]0; if ($t -match ('"' + $k + '"\s+"(\d+)"')) { $n[$k] = [long]$Matches[1] } }
        return @{ present = $true; flags = $n.StateFlags; to = $n.BytesToDownload; done = $n.BytesDownloaded }
    }
    return @{ present = $false; flags = 0; to = 0; done = 0 }
}

# ---- main loop
$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add("http://+:$Port/")
try { $listener.Start() } catch { Log "cannot listen on port ${Port}: $_"; exit 1 }
Log "helper $Version listening on $Port"

while ($listener.IsListening) {
    $ctx = $null
    try {
        $ctx = $listener.GetContext()
        $req = $ctx.Request
        if (-not (Private-Address $req.RemoteEndPoint.Address)) { Reply $ctx 403 @{ error = 'home network only' }; continue }
        $cfg = Load-Config
        $path = $req.Url.AbsolutePath.TrimEnd('/')
        $body = $null
        if ($req.HasEntityBody) {
            $sr = New-Object System.IO.StreamReader($req.InputStream)
            $raw = $sr.ReadToEnd()
            if ($raw.Length -gt 0 -and $raw.Length -lt 10000) { try { $body = $raw | ConvertFrom-Json } catch { } }
        }
        if ($path -eq '/hello') { $st = Splat-Tools $cfg; Reply $ctx 200 @{ app = 'homelab-pc-helper'; version = $Version; name = $env:COMPUTERNAME; paired = [bool]$cfg.token; encode = [bool](Encode-Ready $cfg); encode_error = [string]$script:EncodeError; splat = -not [bool]$script:SplatError; splat_error = [string]$script:SplatError }; continue }
        if ($path -eq '/pair' -and $req.HttpMethod -eq 'POST') {
            if (-not $cfg.code) { Reply $ctx 403 @{ error = 'no pairing code: run the installer again for a new one' }; continue }
            if ([int]$cfg.tries -ge 5) { Reply $ctx 429 @{ error = 'too many wrong codes: run the installer again' }; continue }
            if (-not (Same-Secret ([string]$body.code) ([string]$cfg.code))) {
                $cfg.tries = [int]$cfg.tries + 1; Save-Config $cfg
                Log "wrong pairing code from $($req.RemoteEndPoint.Address)"
                Reply $ctx 403 @{ error = 'wrong code' }; continue
            }
            $cfg.token = New-Token; $cfg.code = ''; $cfg.tries = 0; Save-Config $cfg
            Log "paired with $($req.RemoteEndPoint.Address)"
            Reply $ctx 200 @{ token = $cfg.token; name = $env:COMPUTERNAME; macs = @(Macs) }; continue
        }
        $auth = [string]$req.Headers['Authorization']
        if (-not (Same-Secret $auth ("Bearer " + [string]$cfg.token)) -or -not $cfg.token) { Reply $ctx 401 @{ error = 'not paired' }; continue }
        if ($path -eq '/splat' -and $req.HttpMethod -eq 'POST') {
            try { Reply $ctx 200 (Start-Splat $cfg $body ([string]$req.RemoteEndPoint.Address)) } catch { Reply $ctx 409 @{ error = "$_" } }
            continue
        }
        if ($path -match '^/splat/([0-9a-f]{12})/cancel$' -and $req.HttpMethod -eq 'POST') {
            $st = Join-Path (Join-Path $SplatRoot $Matches[1]) 'status.json'
            if (Test-Path -LiteralPath $st) { $s = Get-Content -LiteralPath $st -Raw | ConvertFrom-Json; if ([int]$s.pid -gt 0) { & taskkill.exe /PID ([int]$s.pid) /T /F 2>$null | Out-Null } }
            Reply $ctx 200 @{ ok = $true }; continue
        }
        if ($path -match '^/splat/([0-9a-f]{12})$') {
            $s = Splat-Status $Matches[1]
            if ($s) { Reply $ctx 200 $s } else { Reply $ctx 404 @{ error = 'no such splat' } }
            continue
        }
        if ($path -eq '/encode' -and $req.HttpMethod -eq 'POST') {
            try { Reply $ctx 200 (Start-Encode $cfg $body ([string]$req.RemoteEndPoint.Address)) } catch { Reply $ctx 409 @{ error = "$_" } }
            continue
        }
        if ($path -match '^/encode/([0-9a-f]{12})/cancel$' -and $req.HttpMethod -eq 'POST') {
            $s = Encode-Status $Matches[1]
            if ($s) {
                $st = Get-Content -LiteralPath (Join-Path (Join-Path $EncodeRoot $Matches[1]) 'status.json') -Raw | ConvertFrom-Json
                if ([int]$st.pid -gt 0) { & taskkill.exe /PID ([int]$st.pid) /T /F 2>$null | Out-Null }
            }
            Reply $ctx 200 @{ ok = $true }; continue
        }
        if ($path -match '^/encode/([0-9a-f]{12})$') {
            $s = Encode-Status $Matches[1]
            if ($s) { Reply $ctx 200 $s } else { Reply $ctx 404 @{ error = 'no such encode' } }
            continue
        }
        switch ($path) {
            '/steam/app' { try { Reply $ctx 200 (Steam-App ([string]$req.QueryString['appid'])) } catch { Reply $ctx 409 @{ error = "$_" } } }
            '/steam/install' {
                try {
                    if ($req.HttpMethod -ne 'POST' -or [string]$body.appid -notmatch '^\d{1,10}$') { throw 'bad Steam number' }
                    Start-Process -FilePath (Join-Path (Steam-Root) 'steam.exe') -ArgumentList "steam://install/$($body.appid)"
                    Log "steam install $($body.appid) asked"
                    Reply $ctx 200 @{ ok = $true }
                } catch { Reply $ctx 409 @{ error = "$_" } }
            }
            '/status' { Reply $ctx 200 (Status $cfg) }
            '/sunshine/start' { try { Reply $ctx 200 (Start-Sunshine) } catch { Reply $ctx 409 @{ error = "$_" } } }
            '/sleep' {
                Reply $ctx 200 @{ ok = $true }
                Log "sleep asked by $($req.RemoteEndPoint.Address)"
                Start-Sleep -Seconds 3
                Add-Type -AssemblyName System.Windows.Forms
                [void][System.Windows.Forms.Application]::SetSuspendState([System.Windows.Forms.PowerState]::Suspend, $false, $false)
            }
            '/files/roots' {
                try { Reply $ctx 200 @{ roots = @(File-Roots | ForEach-Object {
                    @{ id = $_.id; name = $_.name; path_hint = $_.path; kind = $_.kind; writable = $false
                       exists = $true; total = $_.total; free = $_.free }
                }) } } catch { Reply $ctx 400 @{ error = "$_" } }
            }
            '/files/list' {
                try {
                    Reply $ctx 200 (File-List ([string]$req.QueryString['root']) ([string]$req.QueryString['path']) `
                        ([string]$req.QueryString['sort']) (Truthy $req.QueryString['desc']) `
                        (Truthy $req.QueryString['hidden']) ([string]$req.QueryString['kind']))
                } catch { Reply $ctx 400 @{ error = "$_" } }
            }
            '/files/stat' {
                try { Reply $ctx 200 (File-Stat ([string]$req.QueryString['root']) ([string]$req.QueryString['path'])) }
                catch { Reply $ctx 400 @{ error = "$_" } }
            }
            '/files/folder' {
                try { Reply $ctx 200 (File-Folder ([string]$req.QueryString['root']) ([string]$req.QueryString['path'])) }
                catch { Reply $ctx 400 @{ error = "$_" } }
            }
            '/files/search' {
                try {
                    Reply $ctx 200 (File-Search ([string]$req.QueryString['root']) ([string]$req.QueryString['path']) `
                        ([string]$req.QueryString['q']) ([string]$req.QueryString['kind']) `
                        (IntOf $req.QueryString['limit'] 200) (IntOf $req.QueryString['offset'] 0))
                } catch { Reply $ctx 400 @{ error = "$_" } }
            }
            '/files/read' {
                try {
                    $id = [string]$req.QueryString['root']
                    $rel = [string]$req.QueryString['path']
                    $offset = [long]0
                    [void][long]::TryParse([string]$req.QueryString['offset'], [ref]$offset)
                    if ($offset -lt 0) { $offset = 0 }
                    $length = IntOf $req.QueryString['length'] 4194304
                    if ($length -lt 1 -or $length -gt 4194304) { $length = 4194304 }
                    $full = File-Path $id $rel
                    if (-not (Test-Path -LiteralPath $full -PathType Leaf)) { Reply $ctx 404 @{ error = 'no such file on the gaming PC' }; continue }
                    $item = Get-Item -LiteralPath $full -Force
                    $name = [Uri]::EscapeDataString($item.Name)
                    $head = @{ 'x-file-size' = [string]$item.Length; 'x-file-name' = $name; 'accept-ranges' = 'bytes' }
                    if ($offset -ge $item.Length) { Reply-Bytes $ctx 200 ([byte[]]@()) 'application/octet-stream' $head; continue }
                    $n = [int][math]::Min([long]$length, $item.Length - $offset)
                    $buf = New-Object byte[] $n
                    $fs = [IO.File]::Open($full, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
                    try {
                        [void]$fs.Seek($offset, [IO.SeekOrigin]::Begin)
                        $got = 0
                        while ($got -lt $n) {
                            $r = $fs.Read($buf, $got, $n - $got)
                            if ($r -le 0) { break }
                            $got += $r
                        }
                    } finally { $fs.Dispose() }
                    if ($got -lt $n) {
                        if ($got -le 0) { $buf = [byte[]]@() } else { $buf = $buf[0..($got - 1)] }
                    }
                    Reply-Bytes $ctx 200 $buf 'application/octet-stream' $head
                } catch { Reply $ctx 400 @{ error = "$_" } }
            }
            default { Reply $ctx 404 @{ error = 'no such path' } }
        }
    } catch {
        Log "error: $_"
        try { if ($ctx) { Reply $ctx 500 @{ error = 'helper error' } } } catch { }
    }
}
