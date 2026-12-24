# Download portable Moonlight (game streaming), RustDesk (remote to your home PC) and QEMU
# (a Linux VM in a window) into this folder, so the pen can launch them with nothing installed
# on the borrowed PC. Run once, on the pen, with internet:
#   powershell -ExecutionPolicy Bypass -File fetch-tools.ps1
# These binaries are big and update often, so they are fetched rather than shipped in git.

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Write-Host "Fetching portable tools into $here ..."

function Latest($repo, $pattern) {
  $rel = Invoke-RestMethod "https://api.github.com/repos/$repo/releases/latest" -Headers @{ "User-Agent" = "homelab-pen" }
  ($rel.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1)
}

# Moonlight (portable zip) -> moonlight.exe
try {
  $m = Latest "moonlight-stream/moonlight-qt" "MoonlightPortable-x64.*\.zip"
  if ($m) {
    $zip = Join-Path $here "moonlight.zip"
    Invoke-WebRequest $m.browser_download_url -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath (Join-Path $here "moonlight-tmp") -Force
    $exe = Get-ChildItem -Path (Join-Path $here "moonlight-tmp") -Recurse -Filter "Moonlight.exe" | Select-Object -First 1
    if ($exe) { Copy-Item $exe.FullName (Join-Path $here "moonlight.exe") -Force }
    Remove-Item $zip -Force; Remove-Item (Join-Path $here "moonlight-tmp") -Recurse -Force
    Write-Host "  moonlight.exe ready"
  } else { Write-Host "  (no Moonlight portable asset found)" }
} catch { Write-Host "  Moonlight failed: $_" }

# RustDesk (portable exe) -> rustdesk.exe
try {
  $r = Latest "rustdesk/rustdesk" "rustdesk-.*-x86_64\.exe"
  if ($r) {
    Invoke-WebRequest $r.browser_download_url -OutFile (Join-Path $here "rustdesk.exe") -UseBasicParsing
    Write-Host "  rustdesk.exe ready"
  } else { Write-Host "  (no RustDesk exe asset found)" }
} catch { Write-Host "  RustDesk failed: $_" }

# QEMU (official Windows build) -> tools\qemu\qemu-system-x86_64.exe. Large (~150 MB download).
try {
  $qdir = Join-Path $here "qemu"
  if (Test-Path (Join-Path $qdir "qemu-system-x86_64.exe")) {
    Write-Host "  QEMU already present"
  } else {
    Write-Host "  fetching QEMU (large, one time)..."
    $base = "https://qemu.weilnetz.de/w64/"
    $idx = Invoke-WebRequest $base -UseBasicParsing
    $name = ($idx.Links | ForEach-Object { $_.href } | Where-Object { $_ -match '^qemu-w64-setup-\d+\.exe$' } | Sort-Object | Select-Object -Last 1)
    if (-not $name) { throw "no qemu-w64-setup found at $base" }
    $setup = Join-Path $env:TEMP $name
    Write-Host "  downloading $name ..."
    Invoke-WebRequest ($base + $name) -OutFile $setup -UseBasicParsing
    New-Item -ItemType Directory -Force -Path $qdir | Out-Null
    # NSIS silent install into our own folder (nothing is registered on the machine).
    # /D must be the LAST argument and unquoted; keep the pen path space-free.
    Start-Process -FilePath $setup -ArgumentList "/S","/D=$qdir" -Wait
    Remove-Item $setup -Force -ErrorAction SilentlyContinue
    if (Test-Path (Join-Path $qdir "qemu-system-x86_64.exe")) { Write-Host "  QEMU ready (tools\qemu\)" }
    else { Write-Host "  (QEMU setup ran but qemu-system-x86_64.exe not found)" }
  }
} catch { Write-Host "  QEMU failed: $_" }

Write-Host "Done. The pen's RustDesk / Remote desktop / Linux VM buttons will now use these."
