# Homelab PC helper - one Gaussian splat, started by helper.ps1 for POST /splat (owner 2026-12-06).
#
# 1. downloads frames.zip from the Homelab server's one-time media link and unpacks images\
# 2. COLMAP finds where every picture was taken from (sparse model, GPU SIFT + matching)
# 3. Brush trains the splat on the RTX for the asked number of steps and exports splat.ply
# 4. sends splat.ply back to the server's one-time upload link with curl.exe and deletes its work folder copy
# Every command is a fixed template here; the server only picks the links and the number of steps.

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
function Fail([string]$why, [string]$log) {
    $tail = if ($log -and (Test-Path -LiteralPath $log)) { (Get-Content -LiteralPath $log -Tail 3 -ErrorAction SilentlyContinue) -join ' | ' } else { '' }
    Set-State 'failed' @{ error = "$why $tail".Trim() }
    exit 1
}
try {
    Set-State 'download'
    $zip = Join-Path $dir 'frames.zip'
    & curl.exe -sS -f --retry 3 --retry-delay 5 -o $zip $job.input 2> (Join-Path $dir 'curl-in.log') | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail 'could not download the pictures.' (Join-Path $dir 'curl-in.log') }
    $ws = Join-Path $dir 'work'
    Expand-Archive -LiteralPath $zip -DestinationPath $ws -Force
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue

    Set-State 'poses' @{ progress = 'finding camera positions' }
    $clog = Join-Path $dir 'colmap.log'
    & $job.colmap automatic_reconstructor --workspace_path $ws --image_path (Join-Path $ws 'images') `
        --quality medium --single_camera 1 --sparse 1 --dense 0 --use_gpu 1 *> $clog
    if (-not (Test-Path -LiteralPath (Join-Path $ws 'sparse\0\cameras.bin'))) {
        # the CUDA build may not know the newest GPU yet (RTX 50xx): try again on the CPU before giving up
        Set-State 'poses' @{ progress = 'finding camera positions (CPU, slower)' }
        Remove-Item -LiteralPath (Join-Path $ws 'database.db') -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $ws 'sparse') -Recurse -Force -ErrorAction SilentlyContinue
        & $job.colmap automatic_reconstructor --workspace_path $ws --image_path (Join-Path $ws 'images') `
            --quality medium --single_camera 1 --sparse 1 --dense 0 --use_gpu 0 *> ($clog + '.cpu')
    }
    if (-not (Test-Path -LiteralPath (Join-Path $ws 'sparse\0\cameras.bin'))) {
        Fail 'COLMAP could not place the pictures (too blurry, too few, or not overlapping enough).' ($clog + '.cpu')
    }

    Set-State 'training' @{ progress = "0/$($job.steps)" }
    $out = Join-Path $dir 'out'
    New-Item -ItemType Directory -Path $out -Force | Out-Null
    $blog = Join-Path $dir 'brush.log'
    $p = Start-Process -FilePath $job.brush -PassThru -WindowStyle Hidden -RedirectStandardOutput $blog -RedirectStandardError ($blog + '.err') -ArgumentList @(
        "`"$ws`"", '--total-steps', [string]$job.steps, '--export-every', [string]$job.steps, '--export-path', "`"$out`"", '--export-name', 'splat.ply')
    while (-not $p.HasExited) {
        Start-Sleep -Seconds 15
        $last = Get-Content -LiteralPath $blog -Tail 5 -ErrorAction SilentlyContinue | Select-String -Pattern '(\d+)\s*/\s*(\d+)' | Select-Object -Last 1
        if ($last) { Set-State 'training' @{ progress = $last.Matches[0].Value } }
    }
    $ply = Get-ChildItem -LiteralPath $out -Filter '*.ply' -Recurse -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $ply) { Fail 'Brush did not make a splat.' ($blog + '.err') }

    Set-State 'uploading' @{ bytes = $ply.Length }
    & curl.exe -sS -f --retry 3 --retry-delay 5 -T $ply.FullName $job.upload 2> (Join-Path $dir 'curl.log') | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail 'could not send the splat back.' (Join-Path $dir 'curl.log') }
    Remove-Item -LiteralPath $ws -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $out -Recurse -Force -ErrorAction SilentlyContinue
    Set-State 'done'
} catch {
    Set-State 'failed' @{ error = "$_" }
    exit 1
}
