#!/usr/bin/env bash
# Make a Homelab Pen - run this on your HOME computer (Linux/macOS) with the USB stick plugged in.
# It finds the stick and your agent address for you and only asks what it must.
set -euo pipefail
cd "$(dirname "$0")"

# Prefer the agent's own venv Python if it's next door, else a system python3.
PY=""
for c in "../agent/venv/bin/python" "$HOME/homelab-agent/venv/bin/python"; do
  [ -x "$c" ] && { PY="$c"; break; }
done
if [ -z "$PY" ]; then
  if command -v python3 >/dev/null; then PY="python3"
  elif command -v python >/dev/null; then PY="python"
  else
    echo "No Python found. Install Python 3.11+ (e.g. 'sudo apt install python3') and re-run."
    exit 1
  fi
fi

exec "$PY" make_pen.py
