#!/usr/bin/env python3
"""Add Home Assistant's MQTT integration pointing at the local Mosquitto (user "hass"). Safe to run again.

  python3 ha-mqtt-setup.py   (reads HASS_URL / HASS_TOKEN from ~/services/integrations.env and the hass password from
                              ~/services/mosquitto/.passwords)
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

H = Path.home() / "services"


def kv(path: Path) -> dict[str, str]:
    return dict(line.strip().split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))


def main() -> int:
    env, pw = kv(H / "integrations.env"), kv(H / "mosquitto/.passwords")
    url, tok = env["HASS_URL"].rstrip("/"), env["HASS_TOKEN"]

    def call(p: str, body: object = None) -> dict:
        r = urllib.request.Request(url + p, data=json.dumps(body).encode() if body is not None else None,
                                   method="POST" if body is not None else "GET",
                                   headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(r, timeout=60).read() or b"{}")
        except urllib.error.HTTPError as e:
            raise SystemExit(f"Home Assistant said {e.code}: {e.read()[:300]!r}") from None

    if any(e["domain"] == "mqtt" for e in call("/api/config/config_entries/entry")):
        print("Home Assistant: MQTT already set up")
        return 0
    f = call("/api/config/config_entries/flow", {"handler": "mqtt", "show_advanced_options": False})
    if f.get("type") == "menu":
        f = call("/api/config/config_entries/flow/" + f["flow_id"], {"next_step_id": "broker"})
    data = {"broker": "127.0.0.1", "port": 1883, "username": "hass", "password": pw["hass"]}
    names = {d["name"] for d in f.get("data_schema", [])}
    if "protocol" in names:
        data["protocol"] = "3.1.1"
    if "other_settings" in names:
        data["other_settings"] = {"set_client_cert": False, "set_ca_cert": "off", "transport": "tcp"}
    r = call("/api/config/config_entries/flow/" + f["flow_id"], data)
    print("Home Assistant MQTT:", r.get("type"), r.get("title") or r.get("errors"))
    return 0 if r.get("type") == "create_entry" else 1


if __name__ == "__main__":
    sys.exit(main())
