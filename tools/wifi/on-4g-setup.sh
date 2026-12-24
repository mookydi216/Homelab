#!/bin/sh
# Run once with: sudo sh ~/homelab/tools/wifi/on-4g-setup.sh
# 1) installs the app's Wi-Fi helper, 2) pauses the server's own big downloads (system updates, snaps, firmware).
# Undo the second part with: sudo sh ~/homelab/tools/wifi/resume-updates.sh
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
sh "$(dirname "$0")/install.sh"
for t in apt-daily.timer apt-daily-upgrade.timer update-notifier-download.timer fwupd-refresh.timer motd-news.timer; do
  systemctl stop "$t" 2>/dev/null || true; systemctl disable "$t" 2>/dev/null || true
done
snap refresh --hold=720h 2>/dev/null || snap refresh --hold 2>/dev/null || true
echo "System updates paused (resume-updates.sh turns them back on)."
