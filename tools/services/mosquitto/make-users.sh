#!/bin/bash
# Make the Mosquitto users (homelab, hass, ringmqtt) and the ring-mqtt RTSP login, once. Passwords go to
# ~/services/mosquitto/.passwords (mode 600), ~/services/credentials.txt and ~/services/integrations.env.
# Run from ~/services/mosquitto after copying this folder there:  bash make-users.sh && docker compose up -d
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p config data log
if [ ! -s .passwords ]; then
  umask 077
  for u in homelab hass ringmqtt rtsp; do echo "$u=$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24)"; done > .passwords
fi
: > config/passwd; chmod 600 config/passwd
while IFS='=' read -r u p; do
  [ "$u" = rtsp ] && continue
  docker run --rm -u "$(id -u):$(id -g)" -v "$PWD/config:/mosquitto/config" eclipse-mosquitto:2 \
    mosquitto_passwd -b /mosquitto/config/passwd "$u" "$p"
done < .passwords
pw() { grep "^$1=" .passwords | cut -d= -f2-; }
ENV=~/services/integrations.env; CRED=~/services/credentials.txt
touch "$ENV" "$CRED"; chmod 600 "$ENV" "$CRED"
grep -q '^MQTT_HOST=' "$ENV" || cat >> "$ENV" <<EOT
MQTT_HOST=127.0.0.1
MQTT_PORT=1883
MQTT_USER=homelab
MQTT_PASSWORD=$(pw homelab)
RING_RTSP_URL=rtsp://127.0.0.1:8554
RING_RTSP_USER=rtsp
RING_RTSP_PASSWORD=$(pw rtsp)
EOT
grep -q 'Mosquitto MQTT' "$CRED" || cat >> "$CRED" <<EOT

# Mosquitto MQTT <server>:1883 (users: homelab = agent, hass = Home Assistant, ringmqtt = ring-mqtt)
MQTT homelab   password: $(pw homelab)
MQTT hass      password: $(pw hass)
MQTT ringmqtt  password: $(pw ringmqtt)
Ring RTSP user rtsp password: $(pw rtsp)
EOT
echo "Mosquitto users ready."
