#!/usr/bin/env bash
# Run this in the NEW release's agent folder to update the installed Homelab server to it. Nothing is
# asked and nothing is lost: settings, passwords, accounts, keys and data stay; only the program files
# change. If the new version doesn't start, the old one is put back by itself.
set -euo pipefail
cd "$(dirname "$0")"
PY="$HOME/.venvs/homelab-agent/bin/python"
[ -x "$PY" ] || { echo "The Homelab server isn't installed here yet - run ./install.sh instead."; exit 1; }
exec "$PY" server_update.py --from "$(pwd)" "$@"
