#!/bin/bash
# Run once yourself: makes a free Cloudflare WARP WireGuard key (no e-mail, no limit) and starts the download VPN.
#   bash ~/services/vpn/make-warp-key.sh
set -e
cd "$(dirname "$0")"
V=$(curl -s https://api.github.com/repos/ViRb3/wgcf/releases/latest | python3 -c "import json,sys;print(json.load(sys.stdin)['tag_name'])")
curl -sL -o wgcf "https://github.com/ViRb3/wgcf/releases/download/$V/wgcf_${V#v}_linux_amd64" && chmod +x wgcf
[ -f wgcf-account.toml ] || ./wgcf register --accept-tos
./wgcf generate
P=$(sed -n 's/^PrivateKey = //p' wgcf-profile.conf)
A=$(sed -n 's/^Address = //p' wgcf-profile.conf | tr -d ' ' | cut -d, -f1)
PUB=$(sed -n 's/^PublicKey = //p' wgcf-profile.conf)
EP=$(sed -n 's/^Endpoint = //p' wgcf-profile.conf)
IP=$(getent ahostsv4 "${EP%:*}" | awk 'NR==1{print $1}')
cat > .env <<EOT
WIREGUARD_PRIVATE_KEY=$P
WIREGUARD_ADDRESSES=$A
WIREGUARD_PUBLIC_KEY=$PUB
WIREGUARD_ENDPOINT_IP=$IP
WIREGUARD_ENDPOINT_PORT=${EP##*:}
EOT
chmod 600 .env wgcf-account.toml wgcf-profile.conf
echo "WARP key ready. Now: bash ~/services/vpn/switch-on.sh"
