#!/usr/bin/env bash
# One-time server setup for the T-Dongle tunnel (2026-11-22). Run as:  sudo bash tools/dongle-wireguard-setup.sh
#
# What it does (and nothing else):
#   1. installs wireguard-tools
#   2. makes the server's WireGuard key (kept in /etc/wireguard, readable by root only) and interface wg-dongle:
#      the server is 10.77.0.1, the dongle 10.77.0.2, UDP port 51820. No IP forwarding: the dongle can reach
#      this server only, not the rest of your home network.
#   3. a small root helper + systemd path unit: when the Homelab agent writes the dongle's PUBLIC key to
#      <agent>/dongle-wg-peer.pub, the helper checks it is a WireGuard key and sets it as the only peer.
#      (So the agent never needs root, and never sees the server's private key.)
#   4. opens 51820/udp in ufw if ufw is on
# Undo: sudo systemctl disable --now wg-quick@wg-dongle homelab-dongle-wg-peer.path; sudo rm -r /etc/wireguard/wg-dongle.conf
#       /etc/wireguard/dongle.key /usr/local/sbin/homelab-dongle-wg-peer /etc/systemd/system/homelab-dongle-wg-peer.*
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
USER_NAME="${SUDO_USER:-$(id -un)}"
AGENT_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)/homelab/agent"
[ -d "$AGENT_DIR" ] || { echo "no agent folder at $AGENT_DIR"; exit 1; }

apt-get install -y wireguard-tools

umask 077
mkdir -p /etc/wireguard
[ -s /etc/wireguard/dongle.key ] || wg genkey > /etc/wireguard/dongle.key
wg pubkey < /etc/wireguard/dongle.key > /etc/wireguard/dongle.pub
cat > /etc/wireguard/wg-dongle.conf <<'EOF'
# Homelab T-Dongle tunnel. The peer (the dongle) is set by homelab-dongle-wg-peer.
[Interface]
Address = 10.77.0.1/24
ListenPort = 51820
PostUp = wg set %i private-key /etc/wireguard/dongle.key
EOF

cat > /usr/local/sbin/homelab-dongle-wg-peer <<EOF
#!/usr/bin/env bash
# Sets the dongle's public key (written by the Homelab agent) as wg-dongle's only peer.
set -euo pipefail
F="$AGENT_DIR/dongle-wg-peer.pub"
[ -f "\$F" ] || exit 0
KEY="\$(head -c 64 "\$F" | tr -d '[:space:]')"
[[ "\$KEY" =~ ^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=\$ ]] || { echo "not a WireGuard public key"; exit 1; }
for old in \$(wg show wg-dongle peers); do [ "\$old" = "\$KEY" ] || wg set wg-dongle peer "\$old" remove; done
wg set wg-dongle peer "\$KEY" allowed-ips 10.77.0.2/32
EOF
chmod 755 /usr/local/sbin/homelab-dongle-wg-peer

cat > /etc/systemd/system/homelab-dongle-wg-peer.service <<'EOF'
[Unit]
Description=Homelab: set the T-Dongle as the WireGuard peer
After=wg-quick@wg-dongle.service
Requires=wg-quick@wg-dongle.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/homelab-dongle-wg-peer
EOF
cat > /etc/systemd/system/homelab-dongle-wg-peer.path <<EOF
[Unit]
Description=Homelab: watch for a new T-Dongle key
[Path]
PathChanged=$AGENT_DIR/dongle-wg-peer.pub
[Install]
WantedBy=multi-user.target
EOF
# the agent reads the server's PUBLIC key from here
install -m 644 -o "$USER_NAME" /etc/wireguard/dongle.pub "$AGENT_DIR/dongle-wg-server.pub"

systemctl daemon-reload
systemctl enable --now wg-quick@wg-dongle.service homelab-dongle-wg-peer.path
systemctl start homelab-dongle-wg-peer.service || true

if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 51820/udp comment "Homelab T-Dongle tunnel"
  ufw allow in on wg-dongle comment "Homelab T-Dongle tunnel"
fi

echo
echo "Done. wg-dongle is up:"; wg show wg-dongle | sed -n 1,4p
echo
echo "Last step, on your router: forward UDP port 51820 to $(hostname -I | awk '{print $1}')."
echo "Then in the app: Server > Machines > T-Dongle > Turn on the tunnel."
