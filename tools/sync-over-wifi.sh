#!/usr/bin/env bash
# Homelab: pull what the OLD server has, straight over Wi-Fi, with nothing typed in.
# Reads the command that `agent.py peer-offer --save <this folder>\peer-link.txt` wrote on the old
# server (while this drive was still plugged into it), and runs it here. Data only: the identity
# already came from seed/ with install-everything.sh. Run it again any time to top up.
#   bash /media/$USER/*/homelab-linux-install/sync-over-wifi.sh [--library books,music,movies]
set -euo pipefail
PACK="$(cd "$(dirname "$0")" && pwd)"
AGENT="${HOMELAB_DIR:-$HOME/homelab}/agent"
PY="$HOME/.venvs/homelab-agent/bin/python"
[ -x "$PY" ] && [ -f "$AGENT/agent.py" ] || { echo "Install first: bash $PACK/install-everything.sh"; exit 1; }
[ -s "$PACK/peer-link.txt" ] || { echo "peer-link.txt is not on this drive. On the old server run:  agent.py peer-offer --hours 24 --save <drive>\\homelab-linux-install\\peer-link.txt"; exit 1; }
read -r _ _ ADDRESS CODE _ < <(tr -d '\r' < "$PACK/peer-link.txt")
[ -n "${ADDRESS:-}" ] && [ -n "${CODE:-}" ] || { echo "peer-link.txt does not hold a sync command - make it again on the old server."; exit 1; }
cd "$AGENT"
"$PY" agent.py peer-sync "$ADDRESS" "$CODE" --no-identity "$@"
