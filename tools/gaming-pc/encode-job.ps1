# Homelab PC helper - one film encode on the RTX GPU (NVENC), started by helper.ps1 for POST /encode.
#
# Reads the film straight from the Homelab server's short-lived media link, encodes it with hevc_nvenc into this
# job's folder, sends the result back to the server's one-time upload link with curl.exe, and deletes its copy.
# Progress and the result are written to status.json in the job folder (helper.ps1 serves it at GET /encode/<id>).
# The ffmpeg command is built here from a fixed template; the server only chooses codec, quality and 10-bit.

param([Parameter(Mandatory = $true)][string]$JobFile)
$ErrorActionPreference = 'Continue'
$dir = Split-Path -Parent $JobFile
$job = Get-Content -LiteralPath $JobFile -Raw | ConvertFrom-Json
$statusPath = Join-Path $dir 'status.json'

function Set-State([string]$state, [hashtable]$extra = @{}) {
    $s = @{ id = $job.id; state = $state; t = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds(); pid = $PID }
    foreach ($k in $extra.Keys) { $s[$k] = $extra[$k] }
    $tmp = $statusPath + '.tmp'
    ($s | ConvertTo-Json -Compress) | Set-Content -LiteralPath $tmp -Encoding UTF8
    Move-Item -LiteralPath $tmp -Destination $statusPath -Force
}

try {
    $out = Join-Path $dir ('out' + $job.ext)
    $progress = Join-Path $dir 'progress.txt'
    $errLog = Join-Path $dir 'ffmpeg.log'
    $a = @('-hide_banner', '-nostdin', '-y', '-progress', $progress, '-nostats',
           '-reconnect', '1', '-reconnect_on_network_error', '1', '-reconnect_delay_max', '30',
           '-hwaccel', 'cuda', '-i', $job.input, '-map', '0:v:0', '-map', '0:a?')
    if ($job.ext -eq '.mkv') { $a += @('-map', '0:s?', '-map', '0:t?') } else { $a += @('-map', '0:s:0?') }
    if ($job.codec -eq 'h264') {
        $a += @('-c:v', 'h264_nvenc', '-preset', 'p6', '-tune', 'hq', '-rc', 'vbr', '-cq', [string]$job.quality, '-b:v', '0',
                '-maxrate', [string]$job.maxrate, '-bufsize', [string]([int64]$job.maxrate * 2), '-profile:v', 'high', '-pix_fmt', 'yuv420p')
    } else {
        $pix = if ($job.ten_bit) { 'p010le' } else { 'yuv420p' }
        $prof = if ($job.ten_bit) { 'main10' } else { 'main' }
        $a += @('-c:v', 'hevc_nvenc', '-preset', 'p6', '-tune', 'hq', '-rc', 'vbr', '-cq', [string]$job.quality, '-b:v', '0',
                '-maxrate', [string]$job.maxrate, '-bufsize', [string]([int64]$job.maxrate * 2), '-profile:v', $prof,
                '-pix_fmt', $pix, '-tag:v', 'hvc1')
    }
    $a += @('-c:a', 'aac', '-b:a', '320k')
    if ($job.ext -eq '.mkv') { $a += @('-c:s', 'copy', '-c:t', 'copy') } else { $a += @('-c:s', 'mov_text', '-movflags', '+faststart') }
    $a += @('-map_metadata', '0', '-map_chapters', '0', $out)

    Set-State 'encoding'
    & $job.ffmpeg @a 2> $errLog
    $code = $LASTEXITCODE
    if ($code -ne 0 -or -not (Test-Path -LiteralPath $out)) {
        $tail = (Get-Content -LiteralPath $errLog -Tail 4 -ErrorAction SilentlyContinue) -join ' | '
        Set-State 'failed' @{ error = "ffmpeg exit ${code}: $tail" }
        exit 1
    }
    $size = (Get-Item -LiteralPath $out).Length
    Set-State 'uploading' @{ bytes = $size }
    & curl.exe -sS -f --retry 3 --retry-delay 5 -T $out $job.upload 2> (Join-Path $dir 'curl.log') | Out-Null
    if ($LASTEXITCODE -ne 0) {
        $tail = (Get-Content -LiteralPath (Join-Path $dir 'curl.log') -Tail 2 -ErrorAction SilentlyContinue) -join ' | '
        Set-State 'failed' @{ error = "upload failed (curl $LASTEXITCODE): $tail" }
        exit 1
    }
    Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue
    Set-State 'done' @{ bytes = $size }
} catch {
    Set-State 'failed' @{ error = "$_" }
    exit 1
}
