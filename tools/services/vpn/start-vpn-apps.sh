#!/bin/bash
# Boot helper (homelab-vpn-apps.service): the download apps share Gluetun's network, so they can only start once
# Gluetun is up. Docker's own restart can start them first and leave them down; this waits for Gluetun to be
# healthy (max 5 min), then (re)starts qBittorrent + Prowlarr/Radarr/Sonarr/Lidarr/LazyLibrarian inside it.
set -u
cd $HOME/services/vpn && docker compose up -d gluetun
for i in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' gluetun 2>/dev/null)" = healthy ] && break
  sleep 5
done
echo "gluetun: $(docker inspect -f '{{.State.Health.Status}}' gluetun 2>/dev/null)"
cd $HOME/services/qbittorrent && docker compose up -d --force-recreate
cd $HOME/services/arr && docker compose --profile extra up -d --force-recreate
