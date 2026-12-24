#!/bin/bash
# I3: make the home server a Tailscale EXIT NODE, so the phone/laptop can send ALL traffic through the home internet
# (AdGuard filtering + a home IP) from anywhere. Needs sudo once. Run on the server:  bash tools/tailscale-exit-node.sh
set -euo pipefail
echo "== 1. let the kernel forward packets"
echo 'net.ipv4.ip_forward = 1' | sudo tee /etc/sysctl.d/99-tailscale.conf >/dev/null
echo 'net.ipv6.conf.all.forwarding = 1' | sudo tee -a /etc/sysctl.d/99-tailscale.conf >/dev/null
sudo sysctl -p /etc/sysctl.d/99-tailscale.conf
echo "== 2. advertise this machine as an exit node"
sudo tailscale up --advertise-exit-node --accept-dns=false --reset
echo
echo "== 3. approve it ONCE in the Tailscale admin console:"
echo "   https://login.tailscale.com/admin/machines  ->  this machine  ->  ... Edit route settings  ->  tick 'Use as exit node'"
echo "== 4. on the phone: Tailscale app > Exit node > pick this server. Turn it off the same way."
echo "Tip: the server's DNS is AdGuard, so ads and trackers stay blocked on mobile data too."
