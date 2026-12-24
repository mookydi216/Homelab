#!/bin/bash
# Installs Homelab Retro, the app for games and saves with your own Homelab server, from the copy that came with the panel. Runs as root.
A="$(cd "$(dirname "$0")" && pwd)/homelab-retro"; [ -f "$A/install.sh" ] || { echo "its files are missing"; exit 1; }
if [ -d /roms2/ports ]; then R=/roms2; else R=/roms; fi
D="$R/homelab-retro"; mkdir -p "$D" && cp -r "$A/." "$D/" && chown -R ark:ark "$D" 2>/dev/null
cd "$D" && runuser -u ark -- env HOME=/home/ark USER=ark sh install.sh --platform darkos --rom-root "$R" < /dev/null > /tmp/homelab-retro-install.log 2>&1 || { tail -n 1 /tmp/homelab-retro-install.log; exit 1; }
echo "Open it here or in Options, Tools"
