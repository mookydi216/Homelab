#!/usr/bin/env bash
# Homelab: unattended Linux VM with a GUI (loopback VNC) and a network (SSH/web forwarded to loopback).
# One command does the whole install: QEMU, a Debian cloud image, a cloud-init seed, disk and first boot.
# Safe to run again - an existing disk and seed are kept.
#   bash install-vm.sh              install / finish the install
#   bash install-vm.sh --check      just report whether the machine is up (same as the WebUI's check)
# Progress and the final result are on the agent: GET /v1/screen (field "vm") and GET /v1/screen/vm/check.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# works from the repo (tools/vm/) and when install-everything.sh copies it to ~/homelab/tools/
AGENT="${HL_AGENT:-}"
if [ -z "$AGENT" ] || [ ! -d "$AGENT" ]; then
    if [ -d "$HOME/homelab/agent" ]; then AGENT="$HOME/homelab/agent"
    else AGENT="$(cd "$HERE/../../agent" && pwd)"; fi
fi
CHECK=0
[ "${1:-}" = "--check" ] && CHECK=1

if [ "$CHECK" -eq 0 ]; then
    if ! command -v qemu-system-x86_64 >/dev/null || ! command -v qemu-img >/dev/null || ! command -v genisoimage >/dev/null; then
        echo "Installing QEMU and the cloud-init ISO tool..."
        if command -v apt-get >/dev/null; then
            sudo apt-get update -qq
            sudo apt-get install -y -qq qemu-system-x86 qemu-utils genisoimage
        elif command -v dnf >/dev/null; then
            sudo dnf install -y qemu-system-x86 qemu-img genisoimage
        else
            echo "Install QEMU, qemu-img and genisoimage with your package manager, then re-run." >&2
            exit 1
        fi
    fi
fi

cd "$AGENT"
python3 - "$CHECK" <<'PY'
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
PY
