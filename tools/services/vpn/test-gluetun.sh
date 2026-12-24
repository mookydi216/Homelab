#!/bin/bash
# Tests the Gluetun + WARP tunnel ALONE (container "gluetun-test", no published ports), so it can't clash with the
# running qBittorrent/arr ports and doesn't touch them. Prints the routing log lines and the public IP via the tunnel.
# Success = an IP that is NOT the home IP (Cloudflare range, e.g. 104.28.x.x). Then run switch-on.sh for real.
set -u
cd "$(dirname "$0")"
sudo docker rm -f gluetun-test >/dev/null 2>&1
sudo docker run -d --name gluetun-test --cap-add NET_ADMIN --device /dev/net/tun:/dev/net/tun \
  --env-file .env -e VPN_SERVICE_PROVIDER=custom -e VPN_TYPE=wireguard -e WIREGUARD_MTU=1280 \
  -e FIREWALL_OUTBOUND_SUBNETS=192.168.1.0/24,100.64.0.0/10 -e DNS_KEEP_NAMESERVER=off -e TZ=Europe/Lisbon \
  qmcgaw/gluetun:v3 >/dev/null || exit 1
for i in $(seq 1 24); do
  sleep 5
  if sudo docker logs gluetun-test 2>&1 | grep -qiE 'healthy|public ip address is'; then break; fi
done
echo "--- gluetun log (routing / errors / ip) ---"
sudo docker logs gluetun-test 2>&1 | grep -iE 'route|error|warn|healthy|public ip|wireguard' | tail -25
echo "--- restarts: $(sudo docker inspect -f '{{.RestartCount}} state={{.State.Status}}' gluetun-test)"
echo "--- home IP:   $(curl -s --max-time 10 https://ipinfo.io/ip)"
echo "--- tunnel IP: $(sudo docker exec gluetun-test wget -qO- -T 15 https://ipinfo.io/ip 2>&1)"
[ "${KEEP:-0}" = 1 ] || sudo docker rm -f gluetun-test >/dev/null
