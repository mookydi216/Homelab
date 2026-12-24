# Put a self-contained Python on the pen, so the borrowed PC needs nothing at all.
# Run this ONCE, on the pen, on a Windows machine with internet:
#   powershell -ExecutionPolicy Bypass -File fetch-runtime.ps1
# It downloads the official embeddable Python and installs cryptography into its site-packages,
# which run.bat then uses automatically when the host has no Python of its own.
#
# IMPORTANT: packages are built on this PC's FAST local disk and then bulk-copied to the stick.
# Running pip's thousands of tiny writes straight onto a USB stick is pathologically slow
# (it can look hung for 20+ minutes), so we never do that.

$ErrorActionPreference = "Stop"
$here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$pen    = Split-Path -Parent $here
$dst    = Join-Path $pen ".runtime-embed"
$site   = Join-Path $dst "Lib\site-packages"
$wheels = Join-Path $pen "wheels"
$ver    = "3.12.7"

Write-Host "Fetching embeddable Python $ver into $dst ..."
$zip = Join-Path $env:TEMP "py-embed.zip"
Invoke-WebRequest "https://www.python.org/ftp/python/$ver/python-$ver-embed-amd64.zip" -OutFile $zip -UseBasicParsing
if (Test-Path $dst) { Remove-Item $dst -Recurse -Force }
Expand-Archive $zip -DestinationPath $dst -Force
Remove-Item $zip -Force

# Let the embeddable build import installed packages (site-packages), AND put the pen's own
# app folder (the parent of .runtime-embed, i.e. "..") on the import path. Without this the
# embed's pythonNNN._pth disables default path setup, so the app scripts can't import their
# sibling modules (channel, core, identity, vault, workspace) -> ModuleNotFoundError.
Get-ChildItem $dst -Filter "python*._pth" | ForEach-Object {
  $lines = (Get-Content $_.FullName) -replace '^#\s*import site', 'import site'
  if ($lines -notcontains '..') { $lines = @('..') + $lines }
  $lines | Set-Content $_.FullName
}
New-Item -ItemType Directory -Force -Path $site | Out-Null

# Offline wheels bundled by provision.py, if present (so this works with no network too).
$findlinks = @()
if ((Test-Path $wheels) -and (Get-ChildItem $wheels -Filter *.whl -ErrorAction SilentlyContinue)) {
  $findlinks = @("--no-index", "--find-links", $wheels)
}

# Find a full Python on THIS PC to build the packages (fast). The embed's own pip only as a
# last resort, straight to the stick (slow) - most PCs that have internet also have a python/py.
$hostpy = $null
$c = Get-Command python -ErrorAction SilentlyContinue
if ($c -and $c.Source -and (Test-Path $c.Source)) { $hostpy = $c.Source }
if (-not $hostpy -and (Get-Command py -ErrorAction SilentlyContinue)) { $hostpy = "py" }

Write-Host "Installing cryptography into the embedded runtime ..."
if ($hostpy) {
  $tmp = Join-Path $env:TEMP ("pen-embed-site-" + [System.Guid]::NewGuid().ToString("N"))
  New-Item -ItemType Directory -Force -Path $tmp | Out-Null
  try {
    # --no-compile: don't write .pyc bytecode (Python makes it on first run); keeps the tree small.
    if ($hostpy -eq "py") {
      & py -3 -m pip install --no-input --no-compile --target $tmp @findlinks cryptography
    } else {
      & $hostpy -m pip install --no-input --no-compile --target $tmp @findlinks cryptography
    }
    if ($LASTEXITCODE -ne 0) { throw "pip build failed ($LASTEXITCODE)" }
    Write-Host "Copying the packages onto the pen (one bulk write) ..."
    & robocopy $tmp $site /E /NFL /NDL /NP /R:2 /W:2 | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }
  } finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
  }
} else {
  Write-Host "  (no full Python on this PC; bootstrapping pip inside the embed - this is slower)"
  $pip = Join-Path $env:TEMP "get-pip.py"
  Invoke-WebRequest "https://bootstrap.pypa.io/get-pip.py" -OutFile $pip -UseBasicParsing
  & (Join-Path $dst "python.exe") $pip --no-warn-script-location
  & (Join-Path $dst "python.exe") -m pip install --no-compile --no-warn-script-location @findlinks cryptography
  Remove-Item $pip -Force
}

Write-Host "Done. The pen now carries its own Python - run.bat will use it if the PC has none."
