"""Meshtastic MQTT uplink bridge (2026-11-09): lets an always-on, mains-powered gateway node
(the owner's Lilygo T3S3, which has Wi-Fi unlike the T1000-E's BLE-only nRF52840) feed the whole
personal mesh into `mesh_hub` continuously, instead of only when a phone happens to be BLE-connected
to one T1000-E card. This is the "§3.5 MQTT proxy" item from T1000E/HANDOFF.md's original plan.

How it works: a Meshtastic node with its MQTT module enabled and `encryption_enabled = false`
publishes a `ServiceEnvelope{packet, channel_id, gateway_id}` protobuf - with the packet already
mesh-layer DECRYPTED by the firmware itself - to `<root>/2/e/<channelId>/<nodeId>` on whatever
broker it's pointed at (`moduleConfig.mqtt.address`). Firmware source, read directly to confirm this
(not assumed): `firmware/src/mqtt/MQTT.cpp` lines ~784-791 - `encryption_enabled` picks between the
still-encrypted and the already-decoded `MeshPacket` before encoding the envelope. So: point the
gateway node at a local Mosquitto broker on this PC (or any reachable one), leave encryption_enabled
OFF, and this bridge needs no AES/channel-key handling at all - just protobuf decode, using the
official `meshtastic` package's generated `.protobuf` modules (same library already proven against
real hardware by `T1000E/tools/mesh_scan.py`), not a hand-rolled decoder.

Every decoded packet is fed into the same `MeshHub` methods `routes_mesh.py`'s HTTP endpoints use,
tagged with device=`mqtt:<gateway-node-id>` so the web UI can tell MQTT-sourced data from
phone-BLE-sourced data. Node/position/telemetry JSON shapes match
`T1000E/app/.../data/Models.kt` `NodeEntry.toJson()` exactly (`k`,`n`,`net`,`s`,`l`,`la`,`lo`,...) so
both paths land in the same rows without the app and this bridge fighting each other.

Config (`[mesh_mqtt]` in config.toml, all optional, off by default):
    enabled = true
    host = "127.0.0.1"      # a local Mosquitto on this PC is the simplest, safest choice
    port = 1883
    username = ""
    password = ""
    tls = false
    topic_root = "msh"       # must match the gateway node's moduleConfig.mqtt.root

Not covered yet (left for when a second channel/PKI DM needs it): direct messages and any channel
with `encryption_enabled = true` or a custom PSK stay opaque to this bridge by design - decoding
those would mean holding the mesh's AES key on the server, which nobody asked for and changes the
threat model. Broadcast/channel traffic (positions, nodeinfo, telemetry, channel text) is the
overwhelming majority of what a tracker mesh actually produces, so this covers the real use case.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

_SAFE = re.compile(r"[^A-Za-z0-9_.:!-]+")


class MeshMqttBridge:
    def __init__(self, cfg: dict[str, Any], hub: Any, log: Any = None) -> None:
        self.cfg = cfg or {}
        self.hub = hub
        self._log = log  # security.log(kind, detail, device_id) - optional
        self._client: Any = None
        self._connected = False
        self._last_error = ""
        # Set by mesh_serial_bridge.py: the USB radio's own node number. The radio decrypts direct messages
        # addressed to itself, so those arrive readable over USB and are stored as `m:dm:<sender>`.
        self.own_num = 0

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled"))

    def _note(self, detail: str) -> None:
        if self._log:
            try:
                self._log("mesh", detail, "mqtt-bridge")
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "connected": self._connected, "last_error": self._last_error}

    # ------------------------------------------------------------------ lifecycle

    async def run_forever(self) -> None:
        if not self.enabled:
            return
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            self._last_error = "paho-mqtt not installed (pip install paho-mqtt)"
            self._note(f"mesh MQTT bridge disabled: {self._last_error}")
            return

        root = str(self.cfg.get("topic_root", "msh")).strip("/")
        topic = f"{root}/2/e/#"

        client = mqtt.Client(client_id="homelab-mesh-bridge", clean_session=True)
        user = str(self.cfg.get("username", ""))
        pw = str(self.cfg.get("password", ""))
        if user:
            client.username_pw_set(user, pw or None)
        if self.cfg.get("tls"):
            client.tls_set()
        client.reconnect_delay_set(min_delay=1, max_delay=60)

        def on_connect(c, userdata, flags, rc, *a):  # paho v1/v2 compatible signature
            self._connected = rc == 0
            if rc == 0:
                c.subscribe(topic)
                self._note(f"mesh MQTT bridge connected, subscribed to {topic}")
            else:
                self._last_error = f"connect failed, rc={rc}"
                self._note(f"mesh MQTT bridge {self._last_error}")

        def on_disconnect(c, userdata, rc, *a):
            self._connected = False
            self._note(f"mesh MQTT bridge disconnected (rc={rc}), will auto-reconnect")

        def on_message(c, userdata, msg):
            try:
                self._handle(msg.topic, msg.payload)
            except Exception as e:  # a single bad/unexpected packet must never kill the bridge
                self._last_error = f"{type(e).__name__}: {e}"

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        self._client = client

        host = str(self.cfg.get("host", "127.0.0.1"))
        port = int(self.cfg.get("port", 1883))
        try:
            client.connect_async(host, port, keepalive=60)
        except Exception as e:
            self._last_error = f"{type(e).__name__}: {e}"
            self._note(f"mesh MQTT bridge could not start connecting: {self._last_error}")
            return
        client.loop_start()  # paho's own thread owns the socket + reconnects from here on
        try:
            await asyncio.Event().wait()  # keep the asyncio task alive for the life of the process
        finally:
            client.loop_stop()
            client.disconnect()

    # ------------------------------------------------------------------ decode + ingest

    def _patch_node(self, device: str, key: str, frm: int, patch: dict[str, Any]) -> dict[str, Any]:
        """`upsert_nodes` replaces each row wholesale, so a position-only or telemetry-only packet
        must not be written as a bare node dict - that would blank out the name/role/hw-model this
        bridge (or the app) already learned from an earlier NODEINFO packet. Merge onto what's
        stored first, like the app's own in-memory NodeEntry.copy() does client-side."""
        base = self.hub.get_node(key) or {"k": key, "n": frm, "net": "MESHTASTIC", "s": "", "l": ""}
        base.pop("_device", None)
        base.update(patch)
        self.hub.upsert_nodes(device, [base])
        return base

    def _handle(self, topic: str, payload: bytes) -> None:
        from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2

        env = mqtt_pb2.ServiceEnvelope()
        env.ParseFromString(payload)
        packet = env.packet
        if packet.WhichOneof("payload_variant") != "decoded":
            return  # still encrypted (encryption_enabled on that channel, or a PKI DM) - can't read it
        d = packet.decoded
        frm = getattr(packet, "from") & 0xFFFFFFFF
        if frm == 0:
            return
        key = f"m:{frm}"
        device = f"mqtt:{_SAFE.sub('_', env.gateway_id or 'unknown')}"
        now = int(time.time())
        PortNum = portnums_pb2.PortNum

        if d.portnum == PortNum.NODEINFO_APP:
            u = mesh_pb2.User()
            u.ParseFromString(d.payload)
            self._patch_node(device, key, frm, {
                "s": u.short_name, "l": u.long_name, "lh": now * 1000, "role": u.role,
                "hw": u.hw_model, "pk": bool(u.public_key), "lic": u.is_licensed, "mq": True,
            })
        elif d.portnum == PortNum.POSITION_APP:
            pos = mesh_pb2.Position()
            pos.ParseFromString(d.payload)
            if pos.latitude_i == 0 and pos.longitude_i == 0:
                return
            lat, lon = pos.latitude_i / 1e7, pos.longitude_i / 1e7
            t = pos.time * 1000 if pos.time else now * 1000
            self._patch_node(device, key, frm, {"la": lat, "lo": lon, "al": pos.altitude, "pt": t, "lh": now * 1000, "mq": True})
            # "t" is epoch milliseconds, matching the one other position producer there is
            # (the phone's own GPS upload, Kotlin `Location.getTime()` in `MeshRepo.kt` - not seconds).
            self.hub.add_positions(device, [{"src": key, "t": t, "lat": lat, "lon": lon, "alt": pos.altitude}])
        elif d.portnum == PortNum.TELEMETRY_APP:
            from meshtastic.protobuf import telemetry_pb2
            t = telemetry_pb2.Telemetry()
            t.ParseFromString(d.payload)
            node_patch: dict[str, Any] = {"lh": now * 1000, "mq": True}
            sample: dict[str, Any] = {"t": now * 1000}
            if t.HasField("device_metrics"):
                m = t.device_metrics
                if m.HasField("battery_level"):
                    node_patch["b"] = sample["battery"] = m.battery_level
                if m.HasField("voltage"):
                    node_patch["v"] = sample["voltage"] = m.voltage
                if m.HasField("channel_utilization"):
                    node_patch["cu"] = sample["chUtil"] = m.channel_utilization
                if m.HasField("air_util_tx"):
                    node_patch["au"] = sample["airUtil"] = m.air_util_tx
            if t.HasField("environment_metrics"):
                e = t.environment_metrics
                if e.HasField("temperature"):
                    node_patch["tc"] = sample["tempC"] = e.temperature
            self._patch_node(device, key, frm, node_patch)
            if len(sample) > 1:
                self.hub.upsert_nodes(device, [], {key: [sample]})
        elif d.portnum == PortNum.TEXT_MESSAGE_APP:
            to = getattr(packet, "to") & 0xFFFFFFFF
            if self.own_num and to == self.own_num:
                conv = f"m:dm:{frm}"  # a DM to the server's own radio (USB path: already decrypted)
            elif to not in (0, 0xFFFFFFFF):
                return  # a DM we can't read anyway in plaintext-channel mode; only broadcasts land here
            else:
                conv = f"m:ch:{packet.channel}"
            text = d.payload.decode("utf-8", "replace")
            self.hub.add_messages(device, [{
                "c": conv, "f": frm, "t": text, "ts": now * 1000, "p": str(packet.id & 0xFFFFFFFF),
            }])
