#!/usr/bin/env python3
"""Write ~/services/ring-mqtt/data/config.json from ~/services/mosquitto/.passwords (run mosquitto/make-users.sh first).
Keeps an existing config.json. Then: docker compose up -d, and log in to Ring once at http://<server>:55123."""
import json
import os
from pathlib import Path

H = Path.home() / "services"
pw = dict(line.strip().split("=", 1) for line in (H / "mosquitto/.passwords").read_text().splitlines() if "=" in line)
out = H / "ring-mqtt/data/config.json"
out.parent.mkdir(parents=True, exist_ok=True)
if out.exists():
    print("kept", out)
else:
    out.write_text(json.dumps({
        "mqtt_url": "mqtt://host.docker.internal:1883", "mqtt_user": "ringmqtt", "mqtt_pass": pw["ringmqtt"], "mqtt_options": "",
        "livestream_user": "rtsp", "livestream_pass": pw["rtsp"], "disarm_code": "",
        "enable_cameras": True, "enable_modes": False, "enable_panic": False,
        "hass_topic": "homeassistant/status", "ring_topic": "ring", "location_ids": []}, indent=2))
    os.chmod(out, 0o600)
    print("wrote", out)
