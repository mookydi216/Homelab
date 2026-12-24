#!/bin/sh
# Turns the server's automatic updates back on (undo of on-4g-setup.sh). Run: sudo sh ~/homelab/tools/wifi/resume-updates.sh
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
for t in apt-daily.timer apt-daily-upgrade.timer update-notifier-download.timer fwupd-refresh.timer motd-news.timer; do
  systemctl enable --now "$t" 2>/dev/null || true
done
snap refresh --unhold 2>/dev/null || true
echo "System updates back on."
