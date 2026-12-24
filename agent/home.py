"""Smart lights and switches: one list of devices, rooms and scenes, whatever they speak.

Drivers: `tasmota` (MQTT), `zigbee2mqtt` (MQTT), `mqtt` (any topics you give), `wled` (HTTP), `hue` (bridge HTTP),
`ha` (a light of a Home Assistant module set up under Modules: its address and token are reused, not asked again)
and `http` (two URLs). 2026-12-07 (owner: "connect my own smart lights"): `wiz` (WiZ / Philips WiZ bulbs, UDP 38899),
`yeelight` (LAN control on, TCP 55443), `govee` (owner's lights: "LAN Control" on in the Govee Home app,
UDP 4001/4002/4003) and `shelly` (Shelly relays / dimmers / bulbs, HTTP) - all local, no cloud,
found by `discover()` (Lights > Find lights on this network). Every device is controlled with the same three things:
on/off, brightness 0-100 %, and a colour as #rrggbb. State shown comes from MQTT messages or an HTTP read.
"""

from __future__ import annotations

import colorsys
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import homeassistant
import jsonfile

TYPES = ("tasmota", "zigbee2mqtt", "mqtt", "wled", "hue", "ha", "http", "wiz", "yeelight", "shelly", "govee")
POLLED = ("wled", "hue", "ha", "wiz", "yeelight", "shelly", "govee")   # asked over the network; the others tell by MQTT
HEX = re.compile(r"^#?[0-9a-fA-F]{6}$")
NAMES = {"red": "#ff0000", "green": "#00ff00", "blue": "#0000ff", "yellow": "#ffd000", "orange": "#ff8000", "purple": "#8000ff",
         "pink": "#ff40a0", "white": "#ffffff", "warm": "#ffb060", "warm white": "#ffb060", "cool": "#cfe4ff", "cool white": "#cfe4ff", "cyan": "#00ffff"}


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def to_hex(r: float, g: float, b: float) -> str:
    return "#%02x%02x%02x" % (round(r), round(g), round(b))


# --------------------------------------------------------------------------- status helpers
TYPE_WORDS = {"tasmota": "Tasmota", "zigbee2mqtt": "Zigbee", "mqtt": "MQTT", "wled": "WLED light",
              "hue": "Hue light", "ha": "Home Assistant", "http": "Web device"}


def type_word(typ: str) -> str:
    """A friendly name for a smart-home device type."""
    return TYPE_WORDS.get(str(typ), str(typ or "unknown").upper())


def brightness_text(bri: float | None, on: bool = True) -> str:
    """A brightness value (0-255 or 0-1) as a percent, or 'off'."""
    if not on:
        return "off"
    b = float(bri if bri is not None else 0)
    pct = round(b / 255 * 100) if b > 1 else round(b * 100)
    return f"{max(0, min(100, pct))}%"


def device_line(device: dict[str, Any], state: dict[str, Any] | None = None) -> str:
    """One line for a smart-home device: name, type, room and on/off state."""
    d = device or {}
    s = state or {}
    bits = [str(d.get("name") or "?")]
    if d.get("room"):
        bits[0] += f" ({d['room']})"
    on = s.get("on")
    state_word = "on" if on else ("off" if on is False else "state unknown")
    return f"{bits[0]} - {type_word(d.get('type'))} - {state_word}"


def devices_by_room(devices: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """Group device names by room, with an 'Unassigned' bucket, for a home screen."""
    out: dict[str, list[str]] = {}
    for d in (devices or {}).values():
        room = str(d.get("room") or "").strip() or "Unassigned"
        out.setdefault(room, []).append(str(d.get("name") or "?"))
    return out


def home_summary(devices: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A status card for the home: device count, rooms and type breakdown."""
    rows = list((devices or {}).values())
    rooms = devices_by_room(devices)
    by_type: dict[str, int] = {}
    for d in rows:
        t = type_word(d.get("type"))
        by_type[t] = by_type.get(t, 0) + 1
    return {"devices": len(rows), "rooms": len(rooms), "by_type": by_type,
            "text": f"{len(rows)} device{'s' if len(rows) != 1 else ''} in {len(rooms)} room{'s' if len(rooms) != 1 else ''}"}


class Home:
    def __init__(self, path: str | os.PathLike[str], mqtt: Callable[[], Any] = lambda: None,
                 http: Callable[..., Any] | None = None, ha_module: Callable[[str], dict[str, Any] | None] = lambda mid: None) -> None:
        self.path = Path(path)
        self.state: dict[str, Any] = {"devices": {}, "scenes": {}}
        self.state.update(jsonfile.load(self.path, {}))
        self.mqtt = mqtt
        self.http = http or _http
        self.ha_module = ha_module  # module id -> that Home Assistant module's config (url, token), or None
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=1)

    # ------------------------------------------------------------------ devices
    def save_device(self, d: dict[str, Any]) -> dict[str, Any]:
        name = str(d.get("name", "")).strip()[:40]
        typ = str(d.get("type", ""))
        if not name or typ not in TYPES:
            raise ValueError("a name and a type are required")
        cfg = {str(k)[:30]: str(v)[:300] for k, v in (d.get("config") or {}).items()}
        need = {"tasmota": ("topic",), "zigbee2mqtt": ("name",), "mqtt": ("cmd_topic",), "wled": ("url",), "hue": ("url", "user", "light"),
                "ha": ("module", "entity"), "http": ("on_url", "off_url"), "wiz": ("ip",), "yeelight": ("ip",), "shelly": ("ip",), "govee": ("ip",)}[typ]
        miss = [k for k in need if not cfg.get(k)]
        if miss:
            raise ValueError(f"{typ} needs: {', '.join(miss)}")
        did = re.sub(r"[^a-z0-9]+", "-", str(d.get("id") or name).lower()).strip("-")[:30] or "device"
        old = self.state["devices"].get(did, {})
        for k in ("token", "user"):
            if cfg.get(k) == "•••":
                cfg[k] = old.get("config", {}).get(k, "")
        self.state["devices"][did] = {"name": name, "type": typ, "room": str(d.get("room", ""))[:30], "config": cfg}
        self._save()
        return self.public()[did]

    def remove_device(self, did: str) -> bool:
        if self.state["devices"].pop(did, None) is None:
            return False
        for s in self.state["scenes"].values():
            s["items"] = [i for i in s["items"] if i["dev"] != did]
        self._save()
        return True

    def public(self) -> dict[str, dict[str, Any]]:
        return {k: {**v, "id": k, "config": {c: ("•••" if c in ("token", "user") and x else x) for c, x in v["config"].items()}}
                for k, v in self.state["devices"].items()}

    def subscriptions(self) -> list[str]:
        """MQTT filters needed to learn the devices' states."""
        out = []
        for d in self.state["devices"].values():
            c = d["config"]
            if d["type"] == "tasmota":
                out += [f"stat/{c['topic']}/#", f"tele/{c['topic']}/#"]
            elif d["type"] == "zigbee2mqtt":
                out.append(f"zigbee2mqtt/{c['name']}")
            elif d["type"] == "mqtt" and c.get("state_topic"):
                out.append(c["state_topic"])
        return sorted(set(out))

    # ------------------------------------------------------------------ state
    def device_state(self, did: str) -> dict[str, Any]:
        d = self.state["devices"][did]
        c, t = d["config"], d["type"]
        m = self.mqtt()
        st: dict[str, Any] = {"on": None, "bri": None, "color": None}
        try:
            if t == "tasmota" and m is not None:
                v = m.get(f"stat/{c['topic']}/#") | m.get(f"tele/{c['topic']}/#")
                p = v.get(f"stat/{c['topic']}/POWER")
                if p is not None:
                    st["on"] = p.upper() == "ON"
                tele = _json(v.get(f"tele/{c['topic']}/STATE"))
                if tele:
                    st["on"] = str(tele.get("POWER", "")).upper() == "ON" if "POWER" in tele else st["on"]
                    st["bri"] = tele.get("Dimmer")
            elif t == "zigbee2mqtt" and m is not None:
                topic = f"zigbee2mqtt/{c['name']}"
                j = _json((m.get(topic) or {}).get(topic))
                if j:
                    st["on"] = str(j.get("state", "")).upper() == "ON"
                    if "brightness" in j:
                        st["bri"] = round(j["brightness"] * 100 / 254)
                    if isinstance(j.get("color"), dict) and "x" not in j["color"] and "r" in j["color"]:
                        st["color"] = to_hex(j["color"]["r"], j["color"]["g"], j["color"]["b"])
            elif t == "mqtt" and m is not None and c.get("state_topic"):
                v = m.get(c["state_topic"]).get(c["state_topic"])
                if v is not None:
                    st["on"] = v.upper() == c.get("on_payload", "ON").upper()
            elif t in POLLED:
                st.update(self._cached(did, lambda: self._poll(t, c)))
        except Exception:  # noqa: BLE001 - an unreachable device just shows unknown
            pass
        return st

    def _cached(self, did: str, fn: Callable[[], dict[str, Any]], ttl: float = 5) -> dict[str, Any]:
        at, val = self._cache.get(did, (0, {}))
        if time.time() - at > ttl:
            try:
                val, at = fn(), time.time()
            except Exception:  # noqa: BLE001 - unplugged: unknown, and not waited for again in the next half minute
                val, at = {}, time.time() + 25
            self._cache[did] = (at, val)
        return val

    def _poll(self, t: str, c: dict[str, str]) -> dict[str, Any]:
        if t == "wled":
            j = self.http("GET", c["url"].rstrip("/") + "/json/state")
            col = ((j.get("seg") or [{}])[0].get("col") or [[255, 255, 255]])[0]
            return {"on": bool(j.get("on")), "bri": round(j.get("bri", 0) * 100 / 255), "color": to_hex(*col[:3])}
        if t == "wiz":
            r = wiz_call(c["ip"], {"method": "getPilot", "params": {}}).get("result") or {}
            col = (r["r"], r["g"], r["b"]) if all(k in r for k in "rgb") else None
            return {"on": bool(r.get("state")), "bri": r.get("dimming"), "color": to_hex(*col) if col else None}
        if t == "govee":
            d = govee_call(c["ip"], "devStatus", {}, reply=True)
            col = d.get("color") or {}
            return {"on": bool(d.get("onOff")), "bri": d.get("brightness"),
                    "color": to_hex(col.get("r", 0), col.get("g", 0), col.get("b", 0)) if col and any(col.values()) else None}
        if t == "yeelight":
            r = yee_call(c["ip"], "get_prop", ["power", "bright", "rgb"]).get("result") or ["off", "0", "0"]
            rgb = int(r[2] or 0)
            return {"on": r[0] == "on", "bri": int(r[1] or 0), "color": to_hex(rgb >> 16 & 255, rgb >> 8 & 255, rgb & 255) if rgb else None}
        if t == "shelly":
            j = self.http("GET", f"http://{c['ip']}/rpc/Switch.GetStatus?id={c.get('channel', '0')}") if c.get("gen") == "2" \
                else self.http("GET", f"http://{c['ip']}/status")
            if c.get("gen") == "2":
                return {"on": bool(j.get("output"))}
            rel = (j.get("relays") or j.get("lights") or [{}])[int(c.get("channel", "0") or 0)]
            return {"on": bool(rel.get("ison")), "bri": rel.get("brightness")}
        if t == "hue":
            j = self.http("GET", f"{c['url'].rstrip('/')}/api/{c['user']}/lights/{c['light']}")["state"]
            return {"on": bool(j.get("on")), "bri": round(j.get("bri", 0) * 100 / 254)}
        if t == "ha":
            j = homeassistant.state(self._ha(c), c["entity"])
            a = j.get("attributes", {})
            return {"on": j.get("state") == "on", "bri": round(a["brightness"] * 100 / 255) if a.get("brightness") is not None else None,
                    "color": to_hex(*a["rgb_color"]) if a.get("rgb_color") else None}
        return {}

    def _ha(self, c: dict[str, str]) -> dict[str, Any]:
        m = self.ha_module(c["module"])
        if not m:
            raise ValueError(f"the Home Assistant module '{c['module']}' is gone - pick another one")
        return m

    def list(self) -> dict[str, Any]:
        rows = self.public()
        if any(d["type"] in POLLED for d in rows.values()):       # each of those takes up to seconds when it is unplugged
            with ThreadPoolExecutor(min(16, len(rows))) as ex:
                states = list(ex.map(self.device_state, rows))
        else:
            states = [self.device_state(did) for did in rows]
        devs = [{**d, "state": st} for d, st in zip(rows.values(), states)]
        return {"devices": devs, "scenes": sorted(self.state["scenes"]), "rooms": sorted({d["room"] for d in devs if d["room"]}),
                "mqtt": bool(self.mqtt() and self.mqtt().connected)}

    # ------------------------------------------------------------------ control
    def set(self, did: str, on: bool | None = None, bri: int | None = None, color: str | None = None) -> None:
        d = self.state["devices"].get(did)
        if d is None:
            raise KeyError(did)
        if bri is not None:
            bri = max(0, min(100, int(bri)))
            if bri == 0:
                on, bri = False, None
            elif on is None:
                on = True
        if color is not None:
            if color.lower() in NAMES:
                color = NAMES[color.lower()]
            if not HEX.match(color):
                raise ValueError("a colour looks like #ff8800")
            color = "#" + color.lstrip("#").lower()
            if on is None:
                on = True
        c, t = d["config"], d["type"]
        m = self.mqtt()
        self._cache.pop(did, None)
        if t in ("tasmota", "zigbee2mqtt", "mqtt") and m is None:
            raise OSError("MQTT is not set up (Settings > Smart home > MQTT broker)")
        if t == "tasmota":
            base = f"cmnd/{c['topic']}"
            if bri is not None:
                m.publish(f"{base}/Dimmer", str(bri))
            if color is not None:
                m.publish(f"{base}/Color", color)
            if on is not None:
                m.publish(f"{base}/POWER", "ON" if on else "OFF")
        elif t == "zigbee2mqtt":
            msg: dict[str, Any] = {}
            if on is not None:
                msg["state"] = "ON" if on else "OFF"
            if bri is not None:
                msg["brightness"] = round(bri * 254 / 100)
            if color is not None:
                msg["color"] = {"hex": color}
            m.publish(f"zigbee2mqtt/{c['name']}/set", json.dumps(msg))
        elif t == "mqtt":
            if bri is not None and c.get("bri_topic"):
                m.publish(c["bri_topic"], str(bri))
            if color is not None and c.get("color_topic"):
                m.publish(c["color_topic"], color)
            if on is not None:
                m.publish(c["cmd_topic"], c.get("on_payload", "ON") if on else c.get("off_payload", "OFF"), retain=c.get("retain") == "1")
        elif t == "wled":
            body: dict[str, Any] = {}
            if on is not None:
                body["on"] = on
            if bri is not None:
                body["bri"] = max(1, round(bri * 255 / 100))
            if color is not None:
                body["seg"] = [{"col": [list(hex_rgb(color))]}]
            self.http("POST", c["url"].rstrip("/") + "/json/state", body)
        elif t == "hue":
            body = {}
            if on is not None:
                body["on"] = on
            if bri is not None:
                body["bri"] = max(1, round(bri * 254 / 100))
            if color is not None:
                h, s, v = colorsys.rgb_to_hsv(*[x / 255 for x in hex_rgb(color)])
                body.update(hue=round(h * 65535), sat=round(s * 254))
                body.setdefault("bri", max(1, round(v * 254)))
            self.http("PUT", f"{c['url'].rstrip('/')}/api/{c['user']}/lights/{c['light']}/state", body)
        elif t == "ha":
            domain = c["entity"].split(".", 1)[0]  # a light dims and colours; a switch/fan only goes on and off
            svc = "turn_on" if on is not False else "turn_off"
            body: dict[str, Any] = {"entity_id": c["entity"]}
            if bri is not None and domain == "light" and svc == "turn_on":
                body["brightness_pct"] = bri
            if color is not None and domain == "light" and svc == "turn_on":
                body["rgb_color"] = list(hex_rgb(color))
            homeassistant.call(self._ha(c), domain, svc, body)
        elif t == "http":
            if on is not None:
                self.http("POST", c["on_url"] if on else c["off_url"], None)
        elif t == "wiz":
            params: dict[str, Any] = {}
            if on is not None:
                params["state"] = on
            if bri is not None:
                params["dimming"] = max(10, bri)   # WiZ dims 10-100 %
            if color is not None:
                params.update(zip("rgb", hex_rgb(color)))
            wiz_call(c["ip"], {"method": "setPilot", "params": params})
        elif t == "govee":
            if on is not None:
                govee_call(c["ip"], "turn", {"value": 1 if on else 0})
            if bri is not None and on is not False:
                govee_call(c["ip"], "brightness", {"value": max(1, bri)})
            if color is not None and on is not False:
                r, g, b = hex_rgb(color)
                govee_call(c["ip"], "colorwc", {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0})
        elif t == "yeelight":
            if on is not None:
                yee_call(c["ip"], "set_power", ["on" if on else "off", "smooth", 300])
            if bri is not None and on is not False:
                yee_call(c["ip"], "set_bright", [max(1, bri), "smooth", 300])
            if color is not None and on is not False:
                r, g, b = hex_rgb(color)
                yee_call(c["ip"], "set_rgb", [(r << 16) + (g << 8) + b, "smooth", 300])
        elif t == "shelly":
            ch = c.get("channel", "0") or "0"
            if c.get("gen") == "2":
                if on is not None:
                    self.http("GET", f"http://{c['ip']}/rpc/Switch.Set?id={ch}&on={'true' if on else 'false'}")
            else:
                kind = c.get("kind", "relay")   # relay | light (dimmers and bulbs)
                q = []
                if on is not None:
                    q.append("turn=" + ("on" if on else "off"))
                if bri is not None and kind == "light":
                    q.append(f"brightness={bri}")
                if q:
                    self.http("GET", f"http://{c['ip']}/{kind}/{ch}?" + "&".join(q))

    def set_room(self, room: str, **kw: Any) -> int:
        ids = [k for k, d in self.state["devices"].items() if room == "all" or d["room"].lower() == room.lower()]
        return self._set_each([(k, kw) for k in ids])

    def _set_each(self, todo: list[tuple[str, dict[str, Any]]]) -> int:
        """Switch several devices: one unplugged bulb must not leave the ones after it on. Raises when none worked."""
        first: Exception | None = None
        done = 0
        for did, kw in todo:
            try:
                self.set(did, **kw)
                done += 1
            except Exception as e:  # noqa: BLE001
                first = first or e
        if first is not None and not done:
            raise first
        return done

    # ------------------------------------------------------------------ scenes
    def save_scene(self, name: str, items: list[dict[str, Any]]) -> None:
        name = name.strip()[:30]
        if not name:
            raise ValueError("name the scene")
        clean = []
        for i in items:
            if i.get("dev") in self.state["devices"]:
                clean.append({"dev": i["dev"], **{k: i[k] for k in ("on", "bri", "color") if i.get(k) is not None}})
        self.state["scenes"][name] = {"items": clean}
        self._save()

    def capture_scene(self, name: str) -> None:
        """A scene from how everything is right now."""
        items = []
        for did in self.state["devices"]:
            s = self.device_state(did)
            if s["on"] is not None:
                items.append({"dev": did, "on": s["on"], "bri": s["bri"], "color": s["color"]})
        self.save_scene(name, items)

    def delete_scene(self, name: str) -> bool:
        if self.state["scenes"].pop(name, None) is None:
            return False
        self._save()
        return True

    def apply_scene(self, name: str) -> int:
        s = self.state["scenes"].get(name)
        if s is None:
            raise KeyError(name)
        return self._set_each([(i["dev"], {"on": i.get("on"), "bri": i.get("bri") if i.get("on") is not False else None,
                                           "color": i.get("color")}) for i in s["items"]])

    # ------------------------------------------------------------------ names (for the assistant)
    def resolve(self, words: str) -> tuple[str, list[str]]:
        """('room'|'device'|'all'|'', ids) for a phrase such as 'living room lights' or 'desk lamp'."""
        w = " " + re.sub(r"[^a-z0-9 ]", " ", words.lower()) + " "
        w = re.sub(r"\b(the|my|all|lights?|lamps?)\b", " ", w) if re.search(r"\b(all|everything|lights?)\b", w) and not self._named(w) else w
        for did, d in self.state["devices"].items():
            if re.sub(r"[^a-z0-9 ]", "", d["name"].lower()) and f" {re.sub(r'[^a-z0-9 ]', ' ', d['name'].lower()).strip()} " in " " + re.sub(r"\s+", " ", w) + " ":
                return "device", [did]
        for room in sorted({d["room"] for d in self.state["devices"].values() if d["room"]}, key=len, reverse=True):
            if room.lower() in w:
                return "room", [k for k, d in self.state["devices"].items() if d["room"].lower() == room.lower()]
        return "", []

    def _named(self, w: str) -> bool:
        return any(d["name"].lower() in w or (d["room"] and d["room"].lower() in w) for d in self.state["devices"].values())


def _json(s: str | None) -> dict[str, Any] | None:
    try:
        v = json.loads(s) if s else None
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def _http(method: str, url: str, body: Any = None, headers: dict[str, str] | None = None) -> Any:  # noqa: ANN401
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=6) as r:  # noqa: S310 - an address the owner entered for their own device
        raw = r.read(2 * 1024 * 1024)
    return json.loads(raw) if raw.strip() else {}


# ---------------------------------------------------------------- local Wi-Fi bulbs (2026-12-07)
def wiz_call(ip: str, msg: dict[str, Any], timeout: float = 2.0) -> dict[str, Any]:
    import socket as _s
    with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(json.dumps(msg).encode(), (ip, 38899))
        data, _ = sock.recvfrom(4096)
    return json.loads(data or b"{}")


_GOVEE = threading.Lock()


def govee_call(ip: str, cmd: str, data: dict[str, Any], reply: bool = False, timeout: float = 2.0) -> dict[str, Any]:
    """Govee LAN API: commands to UDP 4003; answers come back to UDP 4002 on this machine."""
    import socket as _s
    msg = json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()
    if not reply:
        with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as sock:
            sock.sendto(msg, (ip, 4003))
        return {}
    with _GOVEE, _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as rx:      # every light answers to this one port: one question at a time
        rx.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)
        rx.bind(("", 4002))
        rx.settimeout(timeout)
        with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as sock:
            sock.sendto(msg, (ip, 4003))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data_b, (src, _) = rx.recvfrom(4096)
            except OSError:
                break
            j = (_json(data_b.decode(errors="replace")) or {}).get("msg") or {}
            if src == ip and j.get("cmd") == cmd:
                return j.get("data") or {}
    raise OSError(f"the Govee light at {ip} didn't answer (is LAN Control on in the Govee Home app?)")


def yee_call(ip: str, method: str, params: list[Any], timeout: float = 3.0) -> dict[str, Any]:
    import socket as _s
    with _s.create_connection((ip, 55443), timeout=timeout) as sock:
        sock.sendall((json.dumps({"id": 1, "method": method, "params": params}) + "\r\n").encode())
        buf = b""
        while b"\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
    for line in buf.decode(errors="replace").split("\r\n"):
        j = _json(line)
        if j and j.get("id") == 1:
            if j.get("error"):
                raise OSError(f"Yeelight: {j['error'].get('message', 'refused')}")
            return j
    return {}


def discover(seconds: float = 3.0) -> list[dict[str, Any]]:
    """Wi-Fi lights on this network that answer locally: WiZ (UDP broadcast), Yeelight (multicast search, needs
    "LAN control" on in the Yeelight app) and Shelly (asked on every address the network scan already knows).
    Returns [{type, ip, name, config}] ready for save_device."""
    import socket as _s
    import concurrent.futures as cf
    found: dict[str, dict[str, Any]] = {}
    try:  # WiZ
        with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as sock:
            sock.setsockopt(_s.SOL_SOCKET, _s.SO_BROADCAST, 1)
            sock.settimeout(0.4)
            sock.sendto(b'{"method":"getSystemConfig","params":{}}', ("255.255.255.255", 38899))
            end = time.time() + seconds
            while time.time() < end:
                try:
                    data, (ip, _) = sock.recvfrom(4096)
                except OSError:
                    continue
                r = (_json(data.decode(errors="replace")) or {}).get("result") or {}
                found[ip] = {"type": "wiz", "ip": ip, "name": f"WiZ {r.get('moduleName') or 'light'} ({ip.rsplit('.', 1)[-1]})", "config": {"ip": ip}}
    except OSError:
        pass
    try:  # Govee: multicast scan to 4001, answers to 4002 (needs "LAN Control" on in the Govee Home app)
        with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as rx:
            rx.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)
            rx.bind(("", 4002))
            rx.settimeout(0.4)
            with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as tx:
                tx.setsockopt(_s.IPPROTO_IP, _s.IP_MULTICAST_TTL, 2)
                tx.sendto(b'{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}', ("239.255.255.250", 4001))
            end = time.time() + seconds
            while time.time() < end:
                try:
                    data, (ip, _) = rx.recvfrom(4096)
                except OSError:
                    continue
                d = ((_json(data.decode(errors="replace")) or {}).get("msg") or {}).get("data") or {}
                ip = str(d.get("ip") or ip)
                found[ip] = {"type": "govee", "ip": ip, "name": f"Govee {d.get('sku') or 'light'} ({ip.rsplit('.', 1)[-1]})",
                             "config": {"ip": ip, "sku": str(d.get("sku") or "")}}
    except OSError:
        pass
    try:  # Yeelight
        with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as sock:
            sock.settimeout(0.4)
            sock.sendto(b'M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1982\r\nMAN: "ssdp:discover"\r\nST: wifi_bulb\r\n', ("239.255.255.250", 1982))
            end = time.time() + seconds
            while time.time() < end:
                try:
                    data, (ip, _) = sock.recvfrom(4096)
                except OSError:
                    continue
                name = re.search(r"name: *(.*)", data.decode(errors="replace"))
                found[ip] = {"type": "yeelight", "ip": ip, "name": (name.group(1).strip() if name and name.group(1).strip() else f"Yeelight ({ip.rsplit('.', 1)[-1]})"), "config": {"ip": ip}}
    except OSError:
        pass
    try:  # Shelly: every address the network scan saw
        from host_monitor import network
        ips = [d["ip"] for d in network.devices if d.get("ip") and d["ip"] not in found and not d.get("me")]
    except Exception:  # noqa: BLE001
        ips = []

    def shelly(ip: str) -> dict[str, Any] | None:
        try:
            import urllib.request as _u
            with _u.urlopen(f"http://{ip}/shelly", timeout=1.5) as r:
                j = json.loads(r.read(4000) or b"{}")
        except Exception:  # noqa: BLE001
            return None
        if not (j.get("type") or j.get("model") or j.get("gen")):
            return None
        gen2 = int(j.get("gen") or 1) >= 2
        model = str(j.get("model") or j.get("type") or "Shelly")
        kind = "light" if re.search(r"dim|bulb|rgbw|duo|vintage|SHBLB|SHDM|SHRGBW", model, re.I) else "relay"
        return {"type": "shelly", "ip": ip, "name": f"{j.get('name') or model} ({ip.rsplit('.', 1)[-1]})",
                "config": {"ip": ip, "gen": "2" if gen2 else "1", "kind": kind, "channel": "0"}}
    with cf.ThreadPoolExecutor(16) as pool:
        for row in pool.map(shelly, ips[:254]):
            if row:
                found[row["ip"]] = row
    return sorted(found.values(), key=lambda r: tuple(int(x) for x in r["ip"].split(".")))
