"""The T1000E project's "LP" side channel, spoken by the owner's custom firmware (T1000-E cards and the
T3-S3 base station "MeshINK"): Meshtastic Data packets on PortNum PRIVATE_APP (256) addressed to the
radio itself. First byte = opcode, integers little-endian. Mirrors
`T1000E/firmware/src/modules/optional/T1000Lp/LpProtocol.h` and `LpSettings.h` (protocol 1,
settings blob 190 bytes, status 75 bytes) - change both together.

Pure encode/decode, no I/O: `mesh_radio_control.py` sends these through the USB radio.
"""

from __future__ import annotations

import struct
from typing import Any

PRIVATE_APP = 256

# phone -> device
GET_SETTINGS, SET_SETTINGS, GET_STATUS, CAPSULE_SEND = 0x01, 0x02, 0x03, 0x04
CAPSULE_KEY, GET_STATS, GET_CAPSULE_NODES, SET_PROFILE, ROLLCALL = 0x0A, 0x0F, 0x10, 0x11, 0x13
# device -> phone
ACK, SETTINGS, STATUS, CAPSULE_RX, EVENT, STATS, CAPSULE_NODES = 0x80, 0x81, 0x83, 0x85, 0x8E, 0x8F, 0x90

PKT_TYPES = {"chat": 2, "notice": 3, "group": 5, "ping": 6, "dm": 12}
ACK_ERRORS = {0: "ok", -1: "bad request", -2: "rejected", -3: "refused (duty-cycle budget, queue full or personal mesh off)",
              -4: "not supported on this radio", -128: "unknown command"}

# (name, struct code) in wire order - LpSettings (LpSettings.h, #pragma pack(1))
SETTINGS_FIELDS: list[tuple[str, str]] = [
    ("version", "B"), ("rxMode", "B"), ("cadSymbols", "B"), ("relay", "B"),
    ("bleMode", "B"), ("bleIdleIntervalMs", "H"), ("bleLatency", "B"), ("bleAdvIntervalMs", "H"), ("bleButtonOnMin", "H"),
    ("motionConfirmS", "B"), ("stillAfterS", "H"), ("moveDistanceM", "H"), ("minIntervalS", "H"), ("heartbeatMin", "H"),
    ("hdopMaxX10", "B"), ("gpsRequestTimeoutS", "B"), ("slowMover", "B"),
    ("capsuleEnabled", "B"), ("capsuleFreqHz", "I"), ("capsuleTiers", "B"), ("capsuleNodeId", "H"),
    ("capsuleBeaconMovingS", "H"), ("capsuleBeaconStillS", "H"), ("capsuleStatusS", "H"), ("capsuleTxPowerDbm", "b"),
    ("capsuleRelay", "B"), ("capsuleEncrypt", "B"),
    ("sensorPeriodS", "H"), ("tempAlertLowC", "b"), ("tempAlertHighC", "b"), ("lightAlert", "B"), ("manDown", "B"),
    ("impactG", "B"), ("manDownStillS", "H"), ("noMotionAlarmMin", "H"), ("lostMode", "B"),
    ("trackAuto", "B"), ("trackMinDistM", "B"), ("trackMinIntervalS", "B"),
    ("ledMode", "B"), ("buzzerMode", "B"), ("quietStartH", "B"), ("quietEndH", "B"), ("tzOffsetMin", "h"),
    ("batteryStages", "B"), ("canned0", "24s"), ("canned1", "24s"), ("canned2", "24s"), ("canned3", "24s"),
    ("capsuleListenPct", "B"), ("capsulePreamble", "B"),
    ("sniffAutoFallback", "B"), ("adaptiveDistance", "B"), ("vehicleIntervalS", "H"), ("batteryTargetDays", "H"),
    ("sosBeacon", "B"), ("faceDownDnd", "B"), ("autoNight", "B"), ("knockAction", "B"), ("stealth", "B"), ("profile", "B"),
    ("deadManMin", "B"), ("tempDropAlertC", "B"), ("guard", "B"), ("buddyNode", "I"), ("buddyNet", "B"),
    ("buddyTimeoutMin", "B"), ("morseReadout", "B"), ("nightLight", "B"), ("meshAckRetries", "B"),
    ("meshStoreForward", "B"), ("meshScheduleS", "B"), ("meshAdaptive", "B"), ("summaryHour", "B"), ("meshCrypto", "B"),
]
SETTINGS_FMT = "<" + "".join(c for _, c in SETTINGS_FIELDS)
SETTINGS_SIZE = struct.calcsize(SETTINGS_FMT)  # 190

# The personal-mesh settings a base station's owner edits (the rest are T1000-E card features).
MESH_SETTINGS = ("capsuleEnabled", "capsuleFreqHz", "capsuleTiers", "capsuleBeaconMovingS", "capsuleBeaconStillS",
                 "capsuleStatusS", "capsuleTxPowerDbm", "capsuleRelay", "capsuleEncrypt", "capsuleListenPct",
                 "capsulePreamble", "meshAckRetries", "meshStoreForward", "meshScheduleS", "meshAdaptive", "meshCrypto")

STATUS_FIELDS: list[tuple[str, str]] = [
    ("protocol", "B"), ("motion", "B"), ("trackMode", "B"), ("batteryPct", "B"), ("batteryMv", "H"), ("charging", "B"),
    ("batteryStage", "B"), ("tempCx10", "h"), ("lightPct", "B"), ("sosActive", "B"), ("trackFirst", "I"),
    ("trackEnd", "I"), ("inboxFirst", "I"), ("inboxEnd", "I"), ("uptimeS", "I"), ("gpsOnS", "I"),
    ("drainPctPerDayX10", "h"), ("capsuleId", "H"), ("capsuleNodes", "B"), ("capsuleBudgetMs", "i"),
    ("trackDistM", "I"), ("time", "I"), ("gpsWanted", "B"), ("hasFix", "B"),
    ("stepsToday", "I"), ("activity", "B"), ("cadenceX10", "B"), ("rxMode", "B"),
    ("economyLevel", "B"), ("night", "B"), ("faceDown", "B"), ("guardArmed", "B"), ("morseMode", "B"),
    ("distTodayM", "I"), ("selfTestFails", "H"), ("sharingMinLeft", "H"),
]
STATUS_FMT = "<" + "".join(c for _, c in STATUS_FIELDS)
STATUS_SIZE = struct.calcsize(STATUS_FMT)  # 75
STATS_FIELDS = ("capsuleRx", "capsuleTx", "capsuleRefused", "meshRx", "meshTx", "bootCount")


def _unpack(fields: list[tuple[str, str]], fmt: str, size: int, data: bytes) -> dict[str, Any]:
    data = bytes(data[:size]).ljust(size, b"\0")  # older firmware: a shorter blob, tail zero
    out: dict[str, Any] = {}
    for (name, code), v in zip(fields, struct.unpack(fmt, data)):
        out[name] = v.split(b"\0", 1)[0].decode("utf-8", "replace") if code.endswith("s") else v
    return out


def parse_settings(blob: bytes) -> dict[str, Any]:
    return _unpack(SETTINGS_FIELDS, SETTINGS_FMT, SETTINGS_SIZE, blob)


def build_settings(s: dict[str, Any]) -> bytes:
    vals = []
    for name, code in SETTINGS_FIELDS:
        v = s[name]
        vals.append(str(v).encode("utf-8")[:23] if code.endswith("s") else int(v))
    return struct.pack(SETTINGS_FMT, *vals)


def merge_settings(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Only known, editable personal-mesh fields; values range-checked here as well as in the firmware."""
    limits = {"capsuleFreqHz": (863_000_000, 928_000_000), "capsuleTxPowerDbm": (0, 22), "capsuleListenPct": (0, 90),
              "capsulePreamble": (6, 64), "capsuleTiers": (1, 7), "meshAckRetries": (0, 6), "meshScheduleS": (0, 255),
              "capsuleBeaconMovingS": (60, 65000), "capsuleBeaconStillS": (300, 65000), "capsuleStatusS": (300, 65000)}
    out = dict(current)
    for k, v in patch.items():
        if k not in MESH_SETTINGS:
            raise ValueError(f"unknown or read-only personal-mesh setting: {k}")
        if isinstance(v, bool):
            v = int(v)
        if not isinstance(v, int):
            raise ValueError(f"{k} must be a number")
        lo, hi = limits.get(k, (0, 1))
        if not lo <= v <= hi:
            raise ValueError(f"{k} must be {lo}..{hi}")
        out[k] = v
    return out


def parse_status(blob: bytes) -> dict[str, Any]:
    s = _unpack(STATUS_FIELDS, STATUS_FMT, STATUS_SIZE, blob)
    s["rxModeName"] = {0: "continuous", 1: "duty RX", 2: "CAD sniff"}.get(s["rxMode"], "?")
    s["tempC"] = None if s["tempCx10"] == -32768 else s["tempCx10"] / 10
    return s


def parse_stats(blob: bytes) -> dict[str, Any]:
    blob = bytes(blob[:24]).ljust(24, b"\0")
    return dict(zip(STATS_FIELDS, struct.unpack("<6I", blob)))


def parse_nodes(blob: bytes) -> tuple[int, int, list[dict[str, Any]]]:
    """LP_CAPSULE_NODES payload -> (first index, total, nodes)."""
    first, total, n = blob[0], blob[1], blob[2]
    nodes = []
    for i in range(n):
        o = 3 + i * 20
        if o + 20 > len(blob):
            break
        nid, heard, rssi, snr4, batt, fix, lat, lon, temp = struct.unpack_from("<HIhbBBiib", blob, o)
        nodes.append({"id": f"{nid:04X}", "num": nid, "lastHeard": heard, "rssi": rssi, "snr": snr4 / 4, "batt": batt,
                      "hasFix": bool(fix), "lat": lat / 1e7 if fix else None, "lon": lon / 1e7 if fix else None, "temp": temp})
    return first, total, nodes


def parse_ack(blob: bytes) -> tuple[int, int]:
    op = blob[0] if blob else 0
    res = struct.unpack("<b", blob[1:2])[0] if len(blob) > 1 else -1
    return op, res


def capsule_send(kind: str, text: str, target: int = 0xFFFF, encrypt: bool = True, group: str = "") -> bytes:
    if kind not in PKT_TYPES or kind == "ping":
        raise ValueError("kind must be chat, notice, dm or group")
    if kind == "dm" and not 0 < target < 0xFFFF:
        raise ValueError("a personal-mesh DM needs a target id (hex, e.g. 1A2B)")
    if kind == "group":
        if not group:
            raise ValueError("a group message needs the group name")
        text = f"{group}\n{text}"
    t = text.encode("utf-8")[:200]
    return bytes([CAPSULE_SEND, PKT_TYPES[kind]]) + struct.pack("<HB", target if kind == "dm" else 0xFFFF, 1 if encrypt else 0) + t


def key_exchange(peer: int) -> bytes:
    return bytes([CAPSULE_KEY, 2]) + struct.pack("<HB", peer, 0)
