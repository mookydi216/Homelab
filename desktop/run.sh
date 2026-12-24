#!/usr/bin/env bash
# Homelab Desktop (Linux): makes a local venv on first run, then starts the app window.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv || { echo "Needs Python's venv module: sudo apt install python3-venv"; exit 1; }
fi
# cryptography only when missing (not on every start: slow, and fails without internet)
.venv/bin/python -c "import cryptography" 2>/dev/null || .venv/bin/pip install -q cryptography
exec .venv/bin/python homelab_desktop.py "$@"
