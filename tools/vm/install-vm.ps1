# Homelab: unattended Linux VM with a GUI (loopback VNC) and a network (SSH/web forwarded to loopback).
# One command does the whole install: QEMU, a Debian cloud image, a cloud-init seed, disk and first boot.
# Safe to run again - an existing disk and seed are kept.
#   powershell -ExecutionPolicy Bypass -File install-vm.ps1           install / finish the install
#   powershell -ExecutionPolicy Bypass -File install-vm.ps1 -Check    just report whether it is up
# Progress and the final result are on the agent: GET /v1/screen (field "vm") and GET /v1/screen/vm/check.
param([switch]$Check)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$agent = Join-Path (Split-Path -Parent $here) '..' | Join-Path -ChildPath 'agent'
$agent = (Resolve-Path $agent).Path

if (-not $Check) {
    $qemu = Get-Command qemu-system-x86_64.exe -ErrorAction SilentlyContinue
    $img = Get-Command qemu-img.exe -ErrorAction SilentlyContinue
    if (-not $qemu -or -not $img) {
        Write-Host 'Installing QEMU (winget)...'
        winget install --id SoftwareFreedomConservancy.QEMU -e --accept-source-agreements --accept-package-agreements
        Write-Host 'QEMU installed. Close and reopen this terminal so it is on PATH, then run this script again.'
        exit 0
    }
    python -m pip install --quiet pycdlib 2>$null | Out-Null
}

Push-Location $agent
try {
    $flag = if ($Check) { '1' } else { '0' }
    $code = @'
import json, sys
from pathlib import Path
import server_config as sc
import vm
cfg = dict(sc.CFG.get("vm") or {})
v = vm.LinuxVM(sc.CONFIG_PATH.parent / "vm", port=int(cfg.get("port", 5911)),
               memory=int(cfg.get("memory", 2048)), cpus=int(cfg.get("cpus", 2)),
               disk_gb=int(cfg.get("disk_gb", 24)))
if sys.argv[1] == "1":
    print(json.dumps(v.check(), indent=2))
else:
    print("Installing the Linux VM (first run downloads a cloud image; this takes a few minutes)...")
    result = v.install()
    print(json.dumps(result, indent=2))
    sys.exit(0 if result.get("ready") or not result.get("error") else 1)
'@
    $tmp = Join-Path $env:TEMP 'homelab-vm-install.py'
    [System.IO.File]::WriteAllText($tmp, $code)
    python $tmp $flag
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
finally { Pop-Location }
