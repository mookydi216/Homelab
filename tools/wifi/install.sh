#!/bin/sh
# One-time: lets the Homelab app change the server's Wi-Fi (Manager > Network > Wi-Fi). Run: sudo sh install.sh
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
here=$(dirname "$0")
install -o root -g root -m 0755 "$here/homelab-wifi" /usr/local/sbin/homelab-wifi
echo "${SUDO_USER:?run it with sudo} ALL=(root) NOPASSWD: /usr/local/sbin/homelab-wifi" > /etc/sudoers.d/homelab-wifi
chmod 0440 /etc/sudoers.d/homelab-wifi
visudo -cf /etc/sudoers.d/homelab-wifi
echo "Wi-Fi helper installed."
