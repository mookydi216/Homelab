"""Full control of the server's USB Meshtastic radio ("MeshINK", LilyGo T3-S3 e-paper), 2026-11-13.

Runs inside `mesh_serial_bridge.py` (the process that owns the serial port) and answers the bridge's
localhost command port, next to its original `GET /status` and `POST /send`. The agent reaches it through
`mesh_radio.MeshRadio.command()`; the manager-only public routes are in `routes_mesh_radio.py`.

Commands (method, path -> JSON):
  GET  /radio                 owner, firmware, battery/voltage, uptime, channel/air util, node count, LP status
  GET  /config[?secrets=1]    owner, config sections, module config, channels (PSKs/private key hidden unless asked)
  PUT  /config                {owner?, config?:{section:{...}}, module?:{section:{...}}, channels?:[...], confirm?}
  POST /traceroute            {dest, hop_limit?, channel?}        waits up to 60 s for the answer
  POST /position              {dest, channel?}                    asks a node for its position, waits up to 60 s
  POST /reboot | /shutdown    {seconds?}
  POST /factory-reset-config  {confirm: "FACTORY RESET"}
  GET  /export                {cfg_b64}  DeviceProfile bytes (same .cfg format as the T1000 Companion app backups)
  POST /import                {cfg_b64, confirm: true}
  GET  /lp                    personal mesh: status, stats, settings, heard radios (custom firmware only)
  PUT  /lp/settings           {field: value} (lp_protocol.MESH_SETTINGS)
  POST /lp/send               {kind: chat|notice|dm|group, text, target?, group?, encrypt?}
  POST /lp/keyexchange        {peer}
  POST /lp/rollcall           {}

The LP calls talk to the firmware's PRIVATE_APP side channel (lp_protocol.py); on stock firmware they
time out and `/lp` says `{"available": false}`.
"""

from __future__ import annotations

import base64
import os
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

import lp_protocol as lp

LP_TIMEOUT = 4.0
WAIT_REPLY = 60.0
# config sections a change to which can cut the radio off the mesh or lock the owner out: need confirm
RISKY_CONFIG = {"lora", "device", "bluetooth", "network", "security"}
EDITABLE_CONFIG = {"device", "position", "power", "network", "display", "lora", "bluetooth"}
FACTORY_PHRASE = "FACTORY RESET"


# --------------------------------------------------------------------------- LP request/response

class _LpWaiters:
    """PRIVATE_APP replies from the radio, matched to whoever is waiting for that opcode."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.waiters: list[tuple[Callable[[bytes], bool], threading.Event, list[bytes]]] = []

    def offer(self, payload: bytes) -> None:
        with self.lock:
            for match, ev, box in self.waiters:
                if match(payload):
                    box.append(payload)
                    ev.set()

    def wait(self, match: Callable[[bytes], bool], send: Callable[[], None], timeout: float, until: Callable[[list[bytes]], bool]) -> list[bytes]:
        ev, box = threading.Event(), []  # type: ignore[var-annotated]
        entry = (match, ev, box)
        with self.lock:
            self.waiters.append(entry)
        try:
            send()
            end = time.time() + timeout
            while time.time() < end:
                if ev.wait(max(0.0, end - time.time())):
                    ev.clear()
                    if until(box):
                        break
            return list(box)
        finally:
            with self.lock:
                self.waiters.remove(entry)


LP = _LpWaiters()


def on_packet(packet: dict[str, Any], own_num: int) -> None:
    """Bridge receive hook: hand LP replies (PRIVATE_APP from the radio itself) to the waiters."""
    d = packet.get("decoded") or {}
    port = d.get("portnum")
    if port not in ("PRIVATE_APP", lp.PRIVATE_APP):
        return
    if own_num and int(packet.get("from") or 0) not in (own_num, 0):
        return
    payload = d.get("payload")
    if isinstance(payload, (bytes, bytearray)) and payload:
        LP.offer(bytes(payload))


def _lp_call(iface: Any, own: int, req: bytes, want: set[int], timeout: float = LP_TIMEOUT,
             until: Callable[[list[bytes]], bool] | None = None) -> list[bytes]:
    op = req[0]

    def match(p: bytes) -> bool:
        return p[0] in want or (p[0] == lp.ACK and len(p) > 1 and p[1] == op)

    def send() -> None:
        iface.sendData(req, destinationId=own, portNum=lp.PRIVATE_APP, wantAck=False, wantResponse=False)

    return LP.wait(match, send, timeout, until or (lambda box: True))


def _lp_ack(replies: list[bytes]) -> dict[str, Any]:
    for p in replies:
        if p[0] == lp.ACK:
            _, res = lp.parse_ack(p[1:])
            return {"ok": res == 0, "result": res, "detail": lp.ACK_ERRORS.get(res, str(res))}
    return {"ok": False, "result": None, "detail": "no answer (stock firmware, or the radio is busy)"}


def lp_get(iface: Any, own: int, what: str) -> dict[str, Any] | None:
    op, rep = {"status": (lp.GET_STATUS, lp.STATUS), "settings": (lp.GET_SETTINGS, lp.SETTINGS),
               "stats": (lp.GET_STATS, lp.STATS)}[what]
    for p in _lp_call(iface, own, bytes([op]), {rep}):
        if p[0] == rep:
            return {"status": lp.parse_status, "settings": lp.parse_settings, "stats": lp.parse_stats}[what](p[1:])
    return None


def lp_nodes(iface: Any, own: int) -> list[dict[str, Any]]:
    def done(box: list[bytes]) -> bool:
        got = sum(len(lp.parse_nodes(p[1:])[2]) for p in box if p[0] == lp.CAPSULE_NODES)
        totals = [p[2] for p in box if p[0] == lp.CAPSULE_NODES and len(p) > 2]
        return bool(totals) and got >= totals[0]

    nodes: list[dict[str, Any]] = []
    for p in _lp_call(iface, own, bytes([lp.GET_CAPSULE_NODES]), {lp.CAPSULE_NODES}, until=done):
        if p[0] == lp.CAPSULE_NODES:
            nodes.extend(lp.parse_nodes(p[1:])[2])
    return nodes


def lp_overview(iface: Any, own: int) -> dict[str, Any]:
    status = lp_get(iface, own, "status")
    if status is None:
        return {"available": False}
    settings = lp_get(iface, own, "settings") or {}
    return {"available": True, "status": status, "stats": lp_get(iface, own, "stats") or {},
            "settings": {k: settings.get(k) for k in lp.MESH_SETTINGS} if settings else {},
            "id": f"{status.get('capsuleId', 0):04X}", "nodes": lp_nodes(iface, own)}


# --------------------------------------------------------------------------- Meshtastic side

def _dict(msg: Any) -> dict[str, Any]:
    from google.protobuf.json_format import MessageToDict

    return MessageToDict(msg)


def _own_node(iface: Any) -> dict[str, Any]:
    num = int((iface.getMyNodeInfo() or {}).get("num") or 0)
    for n in (iface.nodes or {}).values():
        if int(n.get("num") or 0) == num:
            return n
    return {}


def radio_status(iface: Any, own: int, with_lp: bool = True) -> dict[str, Any]:
    me = _own_node(iface)
    user = me.get("user") or {}
    metrics = me.get("deviceMetrics") or {}
    meta = _dict(iface.metadata) if getattr(iface, "metadata", None) is not None else {}
    lora = iface.localNode.localConfig.lora
    out = {
        "num": own, "id": user.get("id", ""), "long_name": user.get("longName", ""), "short_name": user.get("shortName", ""),
        "hw_model": user.get("hwModel", "") or meta.get("hwModel", ""), "firmware": meta.get("firmwareVersion", ""),
        "role": _dict(iface.localNode.localConfig.device).get("role", "CLIENT"),
        "region": _dict(lora).get("region", "UNSET"), "modem_preset": _dict(lora).get("modemPreset", "LONG_FAST"),
        "battery": metrics.get("batteryLevel"), "voltage": metrics.get("voltage"),
        "channel_util": metrics.get("channelUtilization"), "air_util_tx": metrics.get("airUtilTx"),
        "uptime_s": metrics.get("uptimeSeconds"), "local_stats": me.get("localStats") or {},
        "nodes": len(iface.nodes or {}),
        "heard_2h": sum(1 for n in (iface.nodes or {}).values() if (n.get("lastHeard") or 0) > time.time() - 7200),
    }
    if with_lp:
        out["lp"] = lp_overview(iface, own)
    return out


def _hide_psk(psk_b64: str) -> str:
    raw = base64.b64decode(psk_b64 or "")
    if not raw:
        return "none"
    if len(raw) == 1:
        return "default" if raw == b"\x01" else f"simple{raw[0] - 1}"
    return f"custom ({len(raw) * 8}-bit)"


def get_config(iface: Any, secrets: bool = False) -> dict[str, Any]:
    node = iface.localNode
    cfg = _dict(node.localConfig)
    if not secrets and "security" in cfg:
        cfg["security"].pop("privateKey", None)
        cfg["security"]["adminKey"] = [f"(set {len(k)})" for k in cfg["security"].get("adminKey", [])]
    mod = _dict(node.moduleConfig)
    if not secrets and "mqtt" in mod and mod["mqtt"].get("password"):
        mod["mqtt"]["password"] = "(set)"
    chans = []
    for ch in node.channels or []:
        d = _dict(ch)
        if d.get("role", "DISABLED") == "DISABLED":
            continue
        st = d.get("settings") or {}
        psk = st.get("psk", "")
        st["pskKind"] = _hide_psk(psk)
        if not secrets:
            st.pop("psk", None)
        chans.append({"index": ch.index, "role": d.get("role", "SECONDARY"), "settings": st})
    me = _own_node(iface).get("user") or {}
    return {"owner": {"long_name": me.get("longName", ""), "short_name": me.get("shortName", "")},
            "config": cfg, "module": mod, "channels": chans, "secrets": secrets}


def _psk(value: str) -> bytes:
    v = (value or "").strip()
    if v == "none":
        return b""
    if v == "default":
        return b"\x01"
    if v == "random":
        return os.urandom(32)
    raw = base64.b64decode(v)
    if len(raw) not in (0, 1, 16, 32):
        raise ValueError("a PSK is none, default, random, or base64 of 16 or 32 bytes")
    return raw


def put_config(iface: Any, body: dict[str, Any]) -> dict[str, Any]:
    """Applies owner / config / module / channel changes in one settings transaction."""
    from google.protobuf.json_format import ParseDict

    node = iface.localNode
    cfg_patch = body.get("config") or {}
    mod_patch = body.get("module") or {}
    ch_patch = body.get("channels") or []
    owner = body.get("owner") or {}
    for sec in cfg_patch:
        if sec not in EDITABLE_CONFIG:
            raise ValueError(f"config section {sec} can't be edited here")
    for sec in mod_patch:
        if not hasattr(node.moduleConfig, sec):
            raise ValueError(f"unknown module section {sec}")
    risky = sorted(set(cfg_patch) & RISKY_CONFIG) + (["channels"] if ch_patch else [])
    if risky and body.get("confirm") is not True:
        return {"ok": False, "needs_confirm": risky,
                "detail": "these changes can cut the radio off the mesh until fixed by hand: send again with confirm"}
    # validate everything on copies first, so a bad field changes nothing
    staged_cfg = {}
    for sec, patch in cfg_patch.items():
        m = type(getattr(node.localConfig, sec))()
        m.CopyFrom(getattr(node.localConfig, sec))
        ParseDict(patch, m)
        staged_cfg[sec] = m
    staged_mod = {}
    for sec, patch in mod_patch.items():
        m = type(getattr(node.moduleConfig, sec))()
        m.CopyFrom(getattr(node.moduleConfig, sec))
        if sec == "mqtt" and patch.get("password") == "(set)":
            patch = {k: v for k, v in patch.items() if k != "password"}
        ParseDict(patch, m)
        staged_mod[sec] = m
    staged_ch = []
    for c in ch_patch:
        idx = int(c.get("index", -1))
        if not 0 <= idx <= 7 or idx >= len(node.channels or []):
            raise ValueError(f"bad channel index {idx}")
        ch = type(node.channels[idx])()
        ch.CopyFrom(node.channels[idx])
        if "name" in c:
            name = str(c["name"])
            if len(name.encode()) > 11:
                raise ValueError("a channel name is at most 11 bytes")
            ch.settings.name = name
        if "psk" in c:
            ch.settings.psk = _psk(str(c["psk"]))
        if "role" in c:
            role = str(c["role"]).upper()
            if role not in ("PRIMARY", "SECONDARY", "DISABLED") or (idx == 0) != (role == "PRIMARY"):
                raise ValueError("channel 0 is the PRIMARY one; others are SECONDARY or DISABLED")
            ch.role = {"DISABLED": 0, "PRIMARY": 1, "SECONDARY": 2}[role]
        for k in ("uplink_enabled", "downlink_enabled"):
            if k in c:
                setattr(ch.settings, k, bool(c[k]))
        if "position_precision" in c:
            ch.settings.module_settings.position_precision = int(c["position_precision"])
        staged_ch.append((idx, ch))
    long_name = str(owner.get("long_name", "")).strip() or None
    short_name = str(owner.get("short_name", "")).strip() or None
    if short_name and len(short_name.encode()) > 4:
        raise ValueError("the short name is at most 4 bytes")
    if long_name and len(long_name.encode()) > 39:
        raise ValueError("the long name is at most 39 bytes")

    changed = []
    node.beginSettingsTransaction()
    if long_name or short_name:
        node.setOwner(long_name=long_name, short_name=short_name)
        changed.append("owner")
        time.sleep(0.3)
    for sec, m in staged_cfg.items():
        getattr(node.localConfig, sec).CopyFrom(m)
        node.writeConfig(sec)
        changed.append(f"config.{sec}")
        time.sleep(0.3)
    for sec, m in staged_mod.items():
        getattr(node.moduleConfig, sec).CopyFrom(m)
        node.writeConfig(sec)
        changed.append(f"module.{sec}")
        time.sleep(0.3)
    for idx, ch in staged_ch:
        node.channels[idx].CopyFrom(ch)
        node.writeChannel(idx)
        changed.append(f"channel{idx}")
        time.sleep(0.3)
    node.commitSettingsTransaction()
    return {"ok": True, "changed": changed}


def export_profile(iface: Any) -> bytes:
    """DeviceProfile .cfg - the CLI's export_profile without the canned-message/ringtone round trips."""
    from meshtastic.protobuf import clientonly_pb2

    prof = clientonly_pb2.DeviceProfile()
    me = _own_node(iface).get("user") or {}
    if me.get("longName"):
        prof.long_name = me["longName"]
    if me.get("shortName"):
        prof.short_name = me["shortName"]
    url = iface.localNode.getURL()
    if url:
        prof.channel_url = url
    prof.config.CopyFrom(iface.localNode.localConfig)
    prof.module_config.CopyFrom(iface.localNode.moduleConfig)
    if iface.localNode.localConfig.position.fixed_position:
        pos = _own_node(iface).get("position") or {}
        if pos.get("latitude") is not None:
            prof.fixed_position.latitude_i = int(round(pos["latitude"] * 1e7))
            prof.fixed_position.longitude_i = int(round(pos.get("longitude", 0) * 1e7))
            prof.fixed_position.altitude = int(pos.get("altitude") or 0)
    return prof.SerializeToString()


def import_profile(iface: Any, data: bytes) -> dict[str, Any]:
    """Like `meshtastic --configure`: owner, channels (URL), fixed position, every config/module section."""
    from meshtastic.protobuf import clientonly_pb2

    prof = clientonly_pb2.DeviceProfile()
    prof.ParseFromString(data)
    node = iface.localNode
    done = []
    node.beginSettingsTransaction()
    if prof.long_name or prof.short_name:
        node.setOwner(long_name=prof.long_name or None, short_name=prof.short_name or None)
        done.append("owner")
        time.sleep(0.5)
    if prof.channel_url:
        node.setURL(prof.channel_url)
        done.append("channels")
        time.sleep(0.5)
    if prof.HasField("fixed_position") and prof.config.position.fixed_position:
        p = prof.fixed_position
        node.setFixedPosition(p.latitude_i / 1e7, p.longitude_i / 1e7, p.altitude)
        done.append("fixed_position")
        time.sleep(0.5)
    for which, src, dst in (("config", prof.config, node.localConfig), ("module", prof.module_config, node.moduleConfig)):
        if not prof.HasField("config" if which == "config" else "module_config"):
            continue
        for f in src.DESCRIPTOR.fields:
            if f.message_type is not None and src.HasField(f.name):
                getattr(dst, f.name).CopyFrom(getattr(src, f.name))
                node.writeConfig(f.name)
                done.append(f"{which}.{f.name}")
                time.sleep(0.5)
    node.commitSettingsTransaction()
    return {"ok": True, "applied": done}


def _wait_response(iface: Any, payload: Any, dest: int, port: int, channel: int, hop_limit: int | None) -> dict[str, Any] | None:
    ev, box = threading.Event(), []  # type: ignore[var-annotated]

    def got(p: dict[str, Any]) -> None:
        box.append(p)
        ev.set()

    kw: dict[str, Any] = {"destinationId": dest, "portNum": port, "wantResponse": True, "onResponse": got, "channelIndex": channel}
    if hop_limit is not None:
        kw["hopLimit"] = hop_limit
    iface.sendData(payload, **kw)
    ev.wait(WAIT_REPLY)
    return box[0] if box else None


def _name(iface: Any, num: int) -> str:
    for n in (iface.nodes or {}).values():
        if int(n.get("num") or 0) == num:
            u = n.get("user") or {}
            return u.get("longName") or u.get("shortName") or f"!{num:08x}"
    return f"!{num:08x}"


def traceroute(iface: Any, own: int, dest: int, hop_limit: int = 7, channel: int = 0) -> dict[str, Any]:
    from meshtastic.protobuf import mesh_pb2, portnums_pb2

    p = _wait_response(iface, mesh_pb2.RouteDiscovery(), dest, portnums_pb2.PortNum.TRACEROUTE_APP, channel, hop_limit)
    if p is None:
        return {"ok": False, "detail": "no answer within 60 s"}
    rd = mesh_pb2.RouteDiscovery()
    rd.ParseFromString((p.get("decoded") or {}).get("payload", b""))

    def hops(start: int, mids: list[int], end: int, snrs: list[int]) -> list[dict[str, Any]]:
        chain = [start, *mids, end]
        return [{"num": n, "name": _name(iface, n),
                 "snr_in": (snrs[i - 1] / 4 if i - 1 < len(snrs) and snrs[i - 1] != -128 else None) if i else None}
                for i, n in enumerate(chain)]

    return {"ok": True, "towards": hops(own, list(rd.route), dest, list(rd.snr_towards)),
            "back": hops(dest, list(rd.route_back), own, list(rd.snr_back)) if rd.snr_back else []}


def request_position(iface: Any, dest: int, channel: int = 0) -> dict[str, Any]:
    from meshtastic.protobuf import mesh_pb2, portnums_pb2

    p = _wait_response(iface, mesh_pb2.Position(), dest, portnums_pb2.PortNum.POSITION_APP, channel, None)
    if p is None:
        return {"ok": False, "detail": "no answer within 60 s (asked; the reply still lands in the hub if it comes later)"}
    pos = (p.get("decoded") or {}).get("position") or {}
    return {"ok": True, "lat": pos.get("latitude"), "lon": pos.get("longitude"), "alt": pos.get("altitude"),
            "time": pos.get("time"), "sats": pos.get("satsInView")}


# --------------------------------------------------------------------------- command dispatch

def _num(v: Any) -> int:  # noqa: ANN401
    s = str(v).strip()
    n = int(s[1:], 16) if s.startswith("!") else int(s, 0)
    if not 0 < n < 0xFFFFFFFF:
        raise ValueError("bad node number")
    return n


def handle(state: dict[str, Any], method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    """One command-port request -> (status, JSON), or None when the path isn't one of ours."""
    url = urlsplit(path)
    route, q = url.path.rstrip("/"), parse_qs(url.query)
    known = {("GET", "/radio"), ("GET", "/config"), ("PUT", "/config"), ("POST", "/traceroute"), ("POST", "/position"),
             ("POST", "/reboot"), ("POST", "/shutdown"), ("POST", "/factory-reset-config"), ("GET", "/export"),
             ("POST", "/import"), ("GET", "/lp"), ("PUT", "/lp/settings"), ("POST", "/lp/send"),
             ("POST", "/lp/keyexchange"), ("POST", "/lp/rollcall")}
    if (method, route) not in known:
        return None
    iface = state.get("iface")
    if iface is None or not iface.isConnected.is_set():
        return 503, {"error": "the USB radio is not connected"}
    own = int(state.get("num") or 0)
    lock = state["send_lock"]
    try:
        if route == "/radio":
            with lock:
                return 200, radio_status(iface, own, with_lp=q.get("lp", ["1"])[0] != "0")
        if route == "/config" and method == "GET":
            return 200, get_config(iface, q.get("secrets", ["0"])[0] == "1")
        if route == "/config":
            with lock:
                out = put_config(iface, body)
            return (200 if out.get("ok") else 409), out
        if route == "/traceroute":
            dest = _num(body.get("dest"))
            hl = max(1, min(7, int(body.get("hop_limit", 7))))
            return 200, traceroute(iface, own, dest, hl, int(body.get("channel", 0)))
        if route == "/position":
            return 200, request_position(iface, _num(body.get("dest")), int(body.get("channel", 0)))
        if route in ("/reboot", "/shutdown"):
            secs = max(2, min(300, int(body.get("seconds", 5))))
            with lock:
                (iface.localNode.reboot if route == "/reboot" else iface.localNode.shutdown)(secs)
            return 200, {"ok": True, "in_s": secs}
        if route == "/factory-reset-config":
            if body.get("confirm") != FACTORY_PHRASE:
                return 409, {"ok": False, "needs_confirm": FACTORY_PHRASE,
                             "detail": "resets the radio's whole config (owner, channels, region) - export a backup first"}
            with lock:
                iface.localNode.factoryReset(full=False)
            return 200, {"ok": True}
        if route == "/export":
            with lock:
                return 200, {"cfg_b64": base64.b64encode(export_profile(iface)).decode()}
        if route == "/import":
            if body.get("confirm") is not True:
                return 409, {"ok": False, "needs_confirm": ["import"], "detail": "overwrites the radio's config"}
            with lock:
                return 200, import_profile(iface, base64.b64decode(str(body.get("cfg_b64", ""))))
        if route == "/lp":
            with lock:
                return 200, lp_overview(iface, own)
        if route == "/lp/settings":
            with lock:
                cur = None
                for p in _lp_call(iface, own, bytes([lp.GET_SETTINGS]), {lp.SETTINGS}):
                    if p[0] == lp.SETTINGS:
                        cur = lp.parse_settings(p[1:])
                if cur is None:
                    return 503, {"error": "the radio doesn't answer personal-mesh commands (stock firmware?)"}
                blob = lp.build_settings(lp.merge_settings(cur, body))
                return 200, _lp_ack(_lp_call(iface, own, bytes([lp.SET_SETTINGS]) + blob, set()))
        if route == "/lp/send":
            target = int(str(body.get("target", "FFFF")), 16)
            req = lp.capsule_send(str(body.get("kind", "chat")), str(body.get("text", "")).strip(), target,
                                  bool(body.get("encrypt", True)), str(body.get("group", "")))
            if not str(body.get("text", "")).strip():
                raise ValueError("text is required")
            if body.get("dry_run"):
                return 200, {"ok": True, "dry_run": True, "bytes": len(req)}
            with lock:
                return 200, _lp_ack(_lp_call(iface, own, req, set()))
        if route == "/lp/keyexchange":
            with lock:
                return 200, _lp_ack(_lp_call(iface, own, lp.key_exchange(int(str(body.get("peer", "0")), 16)), set()))
        if route == "/lp/rollcall":
            with lock:
                return 200, _lp_ack(_lp_call(iface, own, bytes([lp.ROLLCALL, 2]), set()))
    except (ValueError, KeyError, TypeError) as e:
        return 400, {"error": str(e)}
    return 404, {"error": "unknown command"}
