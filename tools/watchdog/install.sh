#!/usr/bin/env bash
# Install the user-level Homelab watchdog. No root needed: it only writes into ~/.config/systemd/user
# and calls the already-installed passwordless systemctl rule when the agent needs a restart.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HOME/homelab/bin" "$HOME/.config/systemd/user"
install -m 755 "$SRC/homelab-watchdog.sh" "$HOME/homelab/bin/homelab-watchdog.sh"
install -m 644 "$SRC/homelab-watchdog.service" "$HOME/.config/systemd/user/homelab-watchdog.service"
install -m 644 "$SRC/homelab-watchdog.timer" "$HOME/.config/systemd/user/homelab-watchdog.timer"
systemctl --user daemon-reload
systemctl --user enable --now homelab-watchdog.timer
echo "Watchdog installed. Status: systemctl --user status homelab-watchdog.timer"
echo "Log: $HOME/.local/state/homelab-watchdog.log"
