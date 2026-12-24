"""A small MQTT 3.1.1 client (no extra libraries): connect with optional user/password and TLS, subscribe with
wildcards, publish (QoS 0), keep the connection alive and reconnect. Last values of subscribed topics are kept so the
smart-home page can show device states."""

from __future__ import annotations

import socket
import ssl
import struct
import threading
import time
from typing import Any, Callable


def enc_len(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (128 if n else 0))
        if not n:
            return bytes(out)


def enc_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack(">H", len(b)) + b


def packet(first: int, body: bytes) -> bytes:
    return bytes([first]) + enc_len(len(body)) + body


def topic_match(filt: str, topic: str) -> bool:
    f, t = filt.split("/"), topic.split("/")
    for i, p in enumerate(f):
        if p == "#":
            return True
        if i >= len(t) or (p != "+" and p != t[i]):
            return False
    return len(f) == len(t)


class Mqtt:
    def __init__(self, host: str, port: int = 1883, user: str = "", password: str = "", tls: bool = False,
                 client_id: str = "homelab", keepalive: int = 30) -> None:
        self.host, self.port, self.user, self.password, self.tls = host, port, user, password, tls
        self.client_id, self.keepalive = client_id, keepalive
        self.latest: dict[str, tuple[str, float]] = {}
        self.subs: list[str] = []
        self.listeners: list[Callable[[str, str], None]] = []
        # raw bytes (camera snapshots): topics ending in "/image" go ONLY here, never into `latest` or `listeners`
        self.raw_listeners: list[Callable[[str, bytes], None]] = []
        self.connected = False
        self.error = ""
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pid = 0

    # -- life cycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="mqtt")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close()

    def _close(self) -> None:
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass

    def _run(self) -> None:
        delay = 2.0
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as e:  # noqa: BLE001 - reconnect on anything
                self.error = str(e)[:150]
            if self.connected:      # it had worked: start again with short waits
                delay = 2.0
            self.connected = False
            self._close()
            if self._stop.wait(delay):
                return
            delay = min(60.0, delay * 2)

    def _session(self) -> None:
        s = socket.create_connection((self.host, self.port), timeout=10)
        if self.tls:
            s = ssl.create_default_context().wrap_socket(s, server_hostname=self.host)
        s.settimeout(self.keepalive / 2)
        self._sock = s
        flags = 0x02 | (0x80 if self.user else 0) | (0x40 if self.user and self.password else 0)
        body = enc_str("MQTT") + bytes([4, flags]) + struct.pack(">H", self.keepalive) + enc_str(self.client_id)
        if self.user:
            body += enc_str(self.user) + (enc_str(self.password) if self.password else b"")
        self._send(packet(0x10, body))
        first, data = self._read_packet()
        if first >> 4 != 2 or len(data) < 2 or data[1] != 0:
            raise OSError(f"the broker refused the connection (code {data[1] if len(data) > 1 else '?'})")
        self.connected, self.error = True, ""
        for f in list(self.subs):
            self._send_subscribe(f)
        pinged = heard = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if now - pinged >= self.keepalive / 2:      # also while messages pour in: the broker counts what WE send
                self._send(b"\xc0\x00")
                pinged = now
            try:
                first, data = self._read_packet()
            except socket.timeout:
                if time.monotonic() - heard > self.keepalive * 2:
                    raise OSError("the broker stopped answering") from None
                continue
            heard = time.monotonic()
            if first >> 4 == 3:
                n = struct.unpack(">H", data[:2])[0]
                topic, payload = data[2:2 + n].decode("utf-8", "replace"), data[2 + n:]
                if (first >> 1) & 3:
                    payload = payload[2:]
                if topic.endswith("/image"):
                    self._got_raw(topic, payload)
                    continue
                self._got(topic, payload.decode("utf-8", "replace"))

    def _got(self, topic: str, payload: str) -> None:
        self.latest[topic] = (payload, time.time())
        if len(self.latest) > 2000:
            for k in sorted(self.latest, key=lambda k: self.latest[k][1])[:500]:
                self.latest.pop(k, None)
        for fn in self.listeners:
            try:
                fn(topic, payload)
            except Exception:  # noqa: BLE001
                pass

    def _got_raw(self, topic: str, payload: bytes) -> None:
        for fn in self.raw_listeners:
            try:
                fn(topic, payload)
            except Exception:  # noqa: BLE001
                pass

    # -- wire
    def _send(self, data: bytes) -> None:
        with self._lock:
            if self._sock is None:
                raise OSError("not connected")
            self._sock.sendall(data)

    def _recv(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))  # type: ignore[union-attr]
            if not chunk:
                raise OSError("the broker closed the connection")
            buf += chunk
        return bytes(buf)

    def _read_packet(self) -> tuple[int, bytes]:
        """One packet. socket.timeout = nothing came; a stop inside a packet is an error, or the rest would be read as a new one."""
        first = self._recv(1)[0]
        try:
            mult, n = 1, 0
            while True:
                b = self._recv(1)[0]
                n += (b & 127) * mult
                if not b & 128:
                    break
                mult *= 128
            return first, self._recv(n) if n else b""
        except socket.timeout:
            raise OSError("the broker stopped in the middle of a message") from None

    def _send_subscribe(self, f: str) -> None:
        self._pid = self._pid % 65535 + 1
        self._send(packet(0x82, struct.pack(">H", self._pid) + enc_str(f) + b"\x00"))

    # -- use
    def subscribe(self, filt: str) -> None:
        if filt not in self.subs:
            self.subs.append(filt)
            if self.connected:
                self._send_subscribe(filt)

    def publish(self, topic: str, payload: str | bytes = "", retain: bool = False) -> None:
        if not self.connected:
            raise OSError("not connected to the MQTT broker" + (f" ({self.error})" if self.error else ""))
        data = payload.encode() if isinstance(payload, str) else payload
        self._send(packet(0x30 | (1 if retain else 0), enc_str(topic) + data))

    def get(self, filt: str) -> dict[str, str]:
        return {t: v for t, (v, _) in list(self.latest.items()) if topic_match(filt, t)}


# --------------------------------------------------------------------------- status helpers
def broker_line(host: str, port: int = 1883, tls: bool = False) -> str:
    """One line for the broker address, for a settings card."""
    return f"{'mqtts' if tls else 'mqtt'}://{host}:{int(port or 1883)}"


def topic_levels(topic: str) -> int:
    """How many parts an MQTT topic has, for a topic-tree view."""
    t = str(topic or "").strip("/")
    return len(t.split("/")) if t else 0


def topic_word(topic: str) -> str:
    """A friendly description of a topic's leaf, e.g. 'stat/desk-lamp/POWER' -> 'power'."""
    parts = [p for p in str(topic or "").split("/") if p]
    leaf = parts[-1] if parts else "?"
    return leaf.replace("_", " ").lower()


def connection_word(connected: bool, error: str = "") -> str:
    """A plain state word for the MQTT link in a status card."""
    if connected:
        return "connected"
    return f"disconnected ({error[:40]})" if error else "disconnected"


def feed_summary(values: dict[str, str]) -> dict[str, Any]:
    """A card for the live topic feed: count and a one-liner."""
    n = len(values or {})
    return {"topics": n, "text": f"{n} live topic{'s' if n != 1 else ''}" if n else "no live topics"}
