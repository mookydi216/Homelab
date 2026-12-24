"""Meshtastic USB-serial bridge (2026-11-13): the owner's LilyGo T3-S3 e-paper ("MeshINK") is plugged
into the server by USB, so it feeds the whole mesh into `mesh_hub` over the cable - no Wi-Fi/MQTT
needed, and the radio keeps its Bluetooth for phones.

Every packet the radio hands us is wrapped in the same `ServiceEnvelope` the MQTT uplink would have
published and passed to `MeshMqttBridge._handle`, so both paths decode identically and land in the
same `mesh.db` rows. On (re)connect the radio's own node database is copied in too, so the Homelab
sees every node the radio already knows (names, last position, battery) at once.

Runs as user service `homelab-mesh-serial` (separate from the agent, so a radio unplug/replug or a
firmware flash never touches the agent). Port: /dev/homelab-lora (udev rule 70-homelab-lora.rules).

Sending (2026-11-13): the agent can't open the serial port (this process owns it), so the bridge also
answers a tiny command port on 127.0.0.1:8796 - `GET /status`, `POST /send {to, channel, text, dry_run}` -
and only for a caller that sends the secret in `mesh-radio-token.txt` (created here, mode 600) as
`X-Radio-Token`. The agent's side is `mesh_radio.py`; the authenticated public route is
`POST /v1/mesh/send` in `routes_mesh.py`. Direct messages to this radio are stored as `m:dm:<sender>`.
"""
from __future__ import annotations

import hmac
import json
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mesh_hub as mesh_hub_mod  # noqa: E402
from mesh_mqtt_bridge import MeshMqttBridge  # noqa: E402

PORT = "/dev/homelab-lora"
CMD_PORT = 8796
TOKEN_PATH = HERE / "mesh-radio-token.txt"
MAX_BYTES = 200


def log(msg: str) -> None:
    print(msg, flush=True)


def copy_nodedb(iface, bridge: MeshMqttBridge, device: str) -> int:
    n = 0
    for num, info in (iface.nodes or {}).items():
        frm = int(info.get("num") or 0)
        if not frm:
            continue
        u = info.get("user") or {}
        patch = {"s": u.get("shortName", ""), "l": u.get("longName", ""), "hw": u.get("hwModel", ""),
                 "role": u.get("role", ""), "usb": True}
        if info.get("lastHeard"):          # a node the radio only knows by name must not lose the time we have
            patch["lh"] = int(info["lastHeard"]) * 1000
        p = info.get("position") or {}
        if p.get("latitude") is not None and p.get("longitude") is not None:
            patch.update({"la": p["latitude"], "lo": p["longitude"], "al": p.get("altitude")})
        m = info.get("deviceMetrics") or {}
        if m:
            patch.update({"b": m.get("batteryLevel"), "v": m.get("voltage")})
        if info.get("snr") is not None:
            patch["snr"] = info["snr"]
        bridge._patch_node(device, f"m:{frm}", frm, {k: v for k, v in patch.items() if v not in (None, "")})
        n += 1
    return n


def load_token(path: Path = TOKEN_PATH) -> str:
    """The shared secret for the command port; made once, readable by this user only."""
    try:
        tok = path.read_text().strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    path.touch(0o600)
    path.chmod(0o600)          # before the secret goes in
    path.write_text(tok + "\n")
    return tok


def handle_command(state: dict[str, Any], method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """One command-port request -> (HTTP status, JSON answer). `state["iface"]` is the open radio or None."""
    iface = state.get("iface")
    up = iface is not None and getattr(iface, "isConnected", None) is not None and iface.isConnected.is_set()
    if method == "GET" and path == "/status":
        return 200, {"connected": up, "id": state.get("gw", ""), "num": state.get("num", 0), "name": state.get("name", "")}
    if method != "POST" or path != "/send":
        return 404, {"error": "unknown command"}
    text = str(body.get("text", "")).strip()
    if not text or len(text.encode("utf-8")) > MAX_BYTES:
        return 400, {"error": f"text must be 1..{MAX_BYTES} bytes"}
    to = body.get("to", "^all")
    if to != "^all":
        try:
            to = int(to)
        except (TypeError, ValueError):
            return 400, {"error": "to must be ^all or a node number"}
        if not 0 < to < 0xFFFFFFFF:
            return 400, {"error": "bad node number"}
    try:
        ch = int(body.get("channel", 0))
    except (TypeError, ValueError):
        return 400, {"error": "bad channel"}
    if not 0 <= ch <= 7:
        return 400, {"error": "bad channel"}
    if body.get("dry_run"):
        return 200, {"ok": True, "dry_run": True, "id": 0, "num": state.get("num", 0), "to": to, "channel": ch}
    if not up:
        return 503, {"error": "the USB radio is not connected"}
    with state["send_lock"]:
        pkt = iface.sendText(text, destinationId=to, wantAck=True, channelIndex=ch)
    pid = int(getattr(pkt, "id", 0) or 0) & 0xFFFFFFFF
    log(f"sent {len(text.encode())} bytes to {to} ch{ch} id={pid:08x}")
    return 200, {"ok": True, "dry_run": False, "id": pid, "num": state.get("num", 0), "to": to, "channel": ch}


def serve_commands(state: dict[str, Any], token: str, port: int = CMD_PORT) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _answer(self, code: int, obj: dict[str, Any]) -> None:
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _run(self, method: str) -> None:
            if not hmac.compare_digest(self.headers.get("X-Radio-Token", ""), token):
                self._answer(401, {"error": "bad token"})
                return
            body: dict[str, Any] = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                if n > 4096:
                    self._answer(413, {"error": "too big"})
                    return
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    self._answer(400, {"error": "bad json"})
                    return
            try:
                self._answer(*handle_command(state, method, self.path, body))
            except Exception as e:  # noqa: BLE001 - report, never kill the bridge
                self._answer(500, {"error": f"{type(e).__name__}: {e}"})

        def do_GET(self) -> None:  # noqa: N802
            self._run("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._run("POST")

        def log_message(self, *a: Any) -> None:
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True, name="mesh-cmd").start()
    return srv


def main() -> int:
    import meshtastic.serial_interface
    from meshtastic.protobuf import mqtt_pb2
    from pubsub import pub

    hub = mesh_hub_mod.MeshHub(HERE / "mesh.db", None, None)
    try:
        hub.db.execute("PRAGMA journal_mode=WAL")  # the agent reads mesh.db while we write
    except Exception as e:  # noqa: BLE001
        log(f"WAL not set: {e}")
    lock = threading.Lock()  # radio callbacks arrive on another thread; one sqlite connection
    bridge = MeshMqttBridge({"enabled": True}, hub)
    state: dict[str, Any] = {"gw": "usb", "iface": None, "send_lock": threading.Lock()}
    try:
        serve_commands(state, load_token())
        log(f"command port 127.0.0.1:{CMD_PORT} ready")
    except OSError as e:
        log(f"command port not started (sending disabled): {e}")

    def on_receive(packet, interface):  # noqa: ANN001
        raw = packet.get("raw")
        if raw is None:
            return
        env = mqtt_pb2.ServiceEnvelope()
        env.packet.CopyFrom(raw)
        env.channel_id = str(packet.get("channel", 0))
        env.gateway_id = state["gw"]
        try:
            with lock:
                bridge._handle("usb", env.SerializeToString())
        except Exception as e:  # noqa: BLE001 - one odd packet must not stop the bridge
            log(f"packet skipped: {e}")

    pub.subscribe(on_receive, "meshtastic.receive")
    while True:
        if not Path(PORT).exists():
            time.sleep(15)
            continue
        iface = None
        try:
            iface = meshtastic.serial_interface.SerialInterface(PORT)
            me = iface.getMyNodeInfo() or {}
            state["gw"] = (me.get("user") or {}).get("id") or "usb"
            state["num"] = int(me.get("num") or 0)
            state["name"] = (me.get("user") or {}).get("longName", "")
            bridge.own_num = state["num"]
            state["iface"] = iface
            with lock:
                n = copy_nodedb(iface, bridge, f"mqtt:{state['gw']}")
            log(f"connected to {state['gw']} ({(me.get('user') or {}).get('longName', '?')}); copied {n} nodes")
            last = time.time()
            while Path(PORT).exists() and iface.isConnected.is_set():
                time.sleep(5)
                if time.time() - last > 900:  # refresh node list (battery, last heard) every 15 min
                    with lock:
                        copy_nodedb(iface, bridge, f"mqtt:{state['gw']}")
                    last = time.time()
            log("radio disconnected")
        except Exception as e:  # noqa: BLE001
            log(f"cannot open {PORT}: {e}")
        state["iface"] = None
        if iface is not None:         # also after an error: an open port would refuse the next try
            try:
                iface.close()
            except Exception:  # noqa: BLE001
                pass
        time.sleep(10)


if __name__ == "__main__":
    raise SystemExit(main())
