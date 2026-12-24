#!/usr/bin/env bash
# Homelab Agent — uninstall / reinstall (Linux)
#
#   ./uninstall.sh              stop & remove the systemd service, sudoers rule and firewall rule,
#                               and delete the virtualenv. KEEPS your data (config.toml, cloud/, *.json).
#   ./uninstall.sh --purge      the above, AND delete config.toml and the data folders in this directory.
#   ./uninstall.sh --reinstall  clean the service/venv, then run ./install.sh again (keeps your config).
#   ./uninstall.sh --yes        don't ask for confirmation.
#
# Run it from the agent folder (where agent.py lives). It will use sudo for the system bits.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$HOME/.venvs/homelab-agent"
PORT=8791
PURGE=0; REINSTALL=0; YES=0
for a in "$@"; do case "$a" in
    --purge) PURGE=1 ;; --reinstall) REINSTALL=1 ;; --yes|-y) YES=1 ;;
    *) echo "unknown option: $a"; exit 2 ;;
esac; done

ok()   { printf '  [ok]   %s\n' "$1"; }
info() { printf '  %s\n' "$1"; }
warn() { printf '  [warn] %s\n' "$1" >&2; }

echo; echo "Homelab Agent — uninstall"; echo "Folder: $DIR"; echo
if [ "$YES" = 0 ] && [ "$REINSTALL" = 0 ]; then
    if [ "$PURGE" = 1 ]; then msg="stop the agent AND DELETE config.toml + data in this folder"; else
        msg="stop and remove the agent service, but KEEP your data"; fi
    read -r -p "This will $msg. Continue? [y/N] " a; [[ "$a" =~ ^[Yy]$ ]] || { info "Cancelled."; exit 0; }
fi

# 1) systemd services (agent + optional wake-on-LAN helper).
for unit in homelab-agent.service homelab-tunnel.service homelab-wol.service; do
    if systemctl list-unit-files 2>/dev/null | grep "^$unit" >/dev/null; then
        sudo systemctl disable --now "$unit" 2>/dev/null || true
        sudo rm -f "/etc/systemd/system/$unit"
        ok "Removed $unit."
    fi
done
sudo systemctl daemon-reload 2>/dev/null || true

# 2) sudoers rule.
if [ -f /etc/sudoers.d/homelab-watch ]; then sudo rm -f /etc/sudoers.d/homelab-watch; ok "Removed sudoers rule."; fi

# 3) firewall rule(s) for the agent port (best effort).
if command -v ufw >/dev/null 2>&1; then
    while sudo ufw status numbered 2>/dev/null | grep "$PORT" >/dev/null; do
        n="$(sudo ufw status numbered | grep "$PORT" | head -1 | sed -E 's/^\[ *([0-9]+)\].*/\1/')"
        [ -n "$n" ] && yes | sudo ufw delete "$n" >/dev/null 2>&1 || break
    done
    ok "Removed firewall rule(s) for port $PORT (if any)."
fi

# 4) virtualenv.
if [ -d "$VENV" ]; then rm -rf "$VENV"; ok "Removed virtualenv ($VENV)."; fi

# 5) reinstall or purge.
if [ "$REINSTALL" = 1 ]; then
    if [ -x "$DIR/install.sh" ]; then echo; info "Reinstalling from $DIR/install.sh …"; echo; exec "$DIR/install.sh"; fi
    warn "install.sh not found next to this script — run it yourself to reinstall."; exit 0
fi

if [ "$PURGE" = 1 ]; then
    if [ "$YES" = 0 ]; then
        read -r -p "DELETE config.toml and data (cloud/, files/, notes/, thumbs/, *.json, keys) in $DIR? [y/N] " a
        [[ "$a" =~ ^[Yy]$ ]] || { info "Kept your data. Done."; exit 0; }
    fi
    rm -rf "$DIR"/{cloud,files,notes,thumbs,apps,update-tmp} "$DIR"/backup-* 2>/dev/null || true
    rm -f  "$DIR"/{update-pending.json,update-status.json,web-password.json} 2>/dev/null || true
    rm -f  "$DIR"/{config.toml,security.json,profiles.json,modules.json,locator.json,access.json,network.json,schedules.json} 2>/dev/null || true
    rm -f  "$DIR"/{seen.json,storage.json,ssh_keys.json,sync-keys.json,ssh-enable.log} 2>/dev/null || true
    rm -f  "$DIR"/{finder-token.txt,desktop-token.txt,pen-token.txt,tunnel-url.txt,device-keys.json} 2>/dev/null || true
    ok "Deleted config and data (the source code in $DIR is left in place)."
else
    echo
    info "Your data is still in $DIR (config.toml, cloud/, profiles.json, locator.json, …)."
    info "Run ./install.sh to start again with the same settings, or add --purge to wipe it."
fi

echo; echo "Done. The agent is stopped and will not start on boot."
