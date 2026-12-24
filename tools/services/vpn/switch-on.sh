#!/bin/bash
# Puts qBittorrent and Prowlarr behind the VPN (backups of their compose files are kept as *.before-vpn).
set -e
S=~/services
[ -s $S/vpn/.env ] || { echo "run make-warp-key.sh first"; exit 1; }
for f in $S/qbittorrent/docker-compose.yml $S/arr/docker-compose.yml; do [ -f $f.before-vpn ] || cp $f $f.before-vpn; done
python3 - <<'P'
import re, pathlib
home = pathlib.Path.home() / "services"
# arr: drop the shared extra_hosts (not allowed with network_mode), every ports line, join Gluetun's network
p = home / "arr/docker-compose.yml"; s = p.read_text()
s = re.sub(r"\n  extra_hosts:\n(    - .*\n)+", "\n", s)
s = re.sub(r"\n    ports: \[[^\]]*\]", "", s)
s = re.sub(r"\n    ports:\n(      - .*\n?)+", "\n", s)
s = re.sub(r"(\n    container_name: (prowlarr|radarr|sonarr|lidarr)\n)(?!    network_mode)", r'\1    network_mode: "container:gluetun"\n', s)
p.write_text(s)
# qBittorrent: same
p = home / "qbittorrent/docker-compose.yml"; s = p.read_text()
s = re.sub(r"\n    ports: \[[^\]]*\]", "", s)
s = re.sub(r"\n    ports:\n(      - .*\n?)+", "\n", s)
s = re.sub(r"\n    extra_hosts:\n(      - .*\n?)+", "\n", s)
s = re.sub(r"(\n    container_name: qbittorrent\n)(?!    network_mode)", r'\1    network_mode: "container:gluetun"\n', s)
p.write_text(s)
P
cd $S/vpn && sudo docker compose up -d
sleep 15
cd $S/qbittorrent && sudo docker compose up -d --force-recreate
cd $S/arr && sudo docker compose --profile extra up -d --force-recreate
echo "VPN address seen by the internet:"; sudo docker exec gluetun wget -qO- https://ipinfo.io/ip || true

# Prowlarr now lives in Gluetun's network: it can't use container names (radarr, sonarr...) any more -
# point its app links at the server's LAN address instead.
set -a; . ~/services/integrations.env; set +a
python3 - <<'P'
import json, os, urllib.request
key = os.environ.get("PROWLARR_API_KEY", "")
def call(path, data=None, method="GET"):
    r = urllib.request.Request("http://127.0.0.1:9696/api/v1" + path, method=method,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"X-Api-Key": key, "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=30).read() or b"null")
for _ in range(30):
    try: apps = call("/applications"); break
    except Exception: import time; time.sleep(5)
port = {"Radarr": 7878, "Sonarr": 8989, "Lidarr": 8686}
for a in apps:
    for f in a["fields"]:
        if f["name"] == "prowlarrUrl": f["value"] = "http://127.0.0.1:9696"
        if f["name"] == "baseUrl" and a["implementation"] in port: f["value"] = f"http://127.0.0.1:{port[a['implementation']]}"
    call(f"/applications/{a['id']}?forceSave=true", a, "PUT")
    print("prowlarr ->", a["name"], "relinked")
# each *arr's download client (qBittorrent) is in the same namespace too
for name, p, ver, envkey in (("radarr", 7878, "v3", "RADARR_API_KEY"), ("sonarr", 8989, "v3", "SONARR_API_KEY"), ("lidarr", 8686, "v1", "LIDARR_API_KEY")):
    k = os.environ.get(envkey, "")
    if not k:
        continue
    def c(path, data=None, method="GET"):
        r = urllib.request.Request(f"http://127.0.0.1:{p}/api/{ver}" + path, method=method,
            data=json.dumps(data).encode() if data is not None else None, headers={"X-Api-Key": k, "Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(r, timeout=30).read() or b"null")
    for _ in range(30):  # just recreated: wait until it answers (it resets connections while starting)
        try: c("/system/status"); break
        except Exception: import time; time.sleep(5)
    try:
        for dc in c("/downloadclient"):
            for f in dc["fields"]:
                if f["name"] == "host": f["value"] = "127.0.0.1"
            c(f"/downloadclient/{dc['id']}?forceSave=true", dc, "PUT")
            print(name, "-> qBittorrent at 127.0.0.1:8085")
    except Exception as e:
        print(name, "download client not changed:", e)
P
