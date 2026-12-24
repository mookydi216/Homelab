#!/usr/bin/env bash
# Launch the Homelab Pen from the USB (Linux / macOS). Self-contained: a small Python
# runtime lives in a venv ON THE PEN (.runtime), so nothing is installed on the borrowed
# computer. The pen client wipes its own temp folder when it exits.
set -euo pipefail
cd "$(dirname "$0")"

PY="$(command -v python3 || command -v python || true)"
if [ -z "$PY" ]; then
  echo "Python 3.11+ must be available on this computer to run the pen client."
  echo "On most Linux live systems it already is; otherwise install Python 3."
  exit 1
fi

RUNTIME="$PWD/.runtime"
# Asked by import, not by folder: a first run that stopped halfway leaves a runtime without cryptography.
if ! "$RUNTIME/bin/python" -c "import cryptography" 2>/dev/null; then
  echo "First run on this pen: creating a private Python environment on the pen…"
  "$PY" -m venv "$RUNTIME"
  # Bundled wheels first (offline). They may be for another system (a pen made on Windows), then PyPI.
  "$RUNTIME/bin/python" -m pip install --quiet --no-index --find-links wheels cryptography 2>/dev/null \
    || "$RUNTIME/bin/python" -m pip install --quiet cryptography
fi

# Graphical UI in your browser by default; run with "cli" for the text menu.
if [ "${1:-}" = "cli" ]; then
  exec "$RUNTIME/bin/python" pen.py
else
  exec "$RUNTIME/bin/python" webui.py
fi
