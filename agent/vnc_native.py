"""Native screens for the phone app (owner, 2026-11-16: "the Screens page is still a web page").

The agent itself talks VNC (RFB 3.8) to the local screen servers - the server's own desktop (x11vnc :5900), the
Linux test machine (QEMU) and the remote browser - keeps the current picture, and hands the phone a JPEG of it plus
takes taps, drags, scrolls and keys back. No browser, no noVNC: the phone draws the picture in its own screen.

One session per screen, opened on first use and closed after IDLE seconds without a request.
"""

from __future__ import annotations

import io
import socket
import struct
import threading
import time
from typing import Any

from PIL import Image

IDLE = 90.0

# X11 keysyms for the keys the phone's key row sends (letters/digits/punctuation use their Latin-1 code)
KEYS = {"enter": 0xFF0D, "tab": 0xFF09, "esc": 0xFF1B, "backspace": 0xFF08, "delete": 0xFFFF, "left": 0xFF51, "up": 0xFF52,
        "right": 0xFF53, "down": 0xFF54, "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
        "ctrl": 0xFFE3, "alt": 0xFFE9, "shift": 0xFFE1, "super": 0xFFEB, "f5": 0xFFC2, "f11": 0xFFC8,
        # 2026-12-18 (AnyDesk-style viewer): the Windows key, every F-key and the rest of a full keyboard
        "win": 0xFFEB, "insert": 0xFF63, "printscreen": 0xFF61, "capslock": 0xFFE5, "menu": 0xFF67, "pause": 0xFF13,
        "space": 0x20, **{f"f{i}": 0xFFBE + i - 1 for i in range(1, 13)}}


def _des_response(password: str, challenge: bytes) -> bytes:
    """VNC authentication: DES of the 16-byte challenge with the password (8 bytes, bits of each byte reversed)."""
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    key = bytes(int(f"{b:08b}"[::-1], 2) for b in password.encode("latin-1")[:8].ljust(8, b"\0"))
    enc = Cipher(TripleDES(key * 3), modes.ECB()).encryptor()   # 3DES with K1=K2=K3 is single DES
    return enc.update(challenge) + enc.finalize()


class Session:
    def __init__(self, port: int, password: str = "", host: str = "127.0.0.1") -> None:
        self.host = str(host or "127.0.0.1")
        self.sock = socket.create_connection((self.host, port), timeout=10)
        self.lock = threading.Lock()
        self.used = time.time()
        self.closed = False
        self.version = 0
        self.clip, self.clip_at = "", 0.0
        try:
            self._handshake(password)
        except BaseException:
            self.sock.close()
            raise
        threading.Thread(target=self._reader, daemon=True, name=f"vnc-{self.host}:{port}").start()
        self.request(full=True)

    # ---- low level
    def _recv(self, n: int) -> bytes:
        buf = bytearray(n)                                 # filled in place: a full screen is several MB in small pieces
        view, got = memoryview(buf), 0
        while got < n:
            k = self.sock.recv_into(view[got:])
            if not k:
                raise ConnectionError("the screen server closed the connection")
            got += k
        return bytes(buf)

    def _send(self, data: bytes) -> None:
        with self.lock:
            self.sock.sendall(data)

    def _handshake(self, password: str) -> None:
        self._recv(12)                                    # "RFB 003.00x\n"
        self.sock.sendall(b"RFB 003.008\n")
        n = self._recv(1)[0]
        if n == 0:
            raise ConnectionError("the screen server refused: " + self._recv(struct.unpack(">I", self._recv(4))[0]).decode(errors="replace"))
        types = self._recv(n)
        if 1 in types:
            self.sock.sendall(b"\x01")
        elif 2 in types:
            self.sock.sendall(b"\x02")
            self.sock.sendall(_des_response(password, self._recv(16)))
        else:
            raise ConnectionError("no supported VNC security type")
        if struct.unpack(">I", self._recv(4))[0] != 0:
            raise PermissionError("the screen's VNC password was not accepted")
        self.sock.sendall(b"\x01")                         # shared: other viewers stay connected
        w, h = struct.unpack(">HH", self._recv(4))
        self._recv(16)                                     # the server's pixel format: we set our own below
        self.name = self._recv(struct.unpack(">I", self._recv(4))[0]).decode(errors="replace")
        self.w, self.h = w, h
        self.fb = Image.new("RGB", (w, h))
        self.version += 1
        # 32 bits, little endian, true colour, R<<16 G<<8 B: pixels arrive as B,G,R,X bytes
        self.sock.sendall(struct.pack(">BxxxBBBBHHHBBBxxx", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        self.sock.sendall(struct.pack(">BxH", 2, 2) + struct.pack(">ii", 0, -223))   # raw + DesktopSize
        self.sock.settimeout(None)

    def request(self, full: bool = False) -> None:
        self._send(struct.pack(">BBHHHH", 3, 0 if full else 1, 0, 0, self.w, self.h))

    def _reader(self) -> None:
        try:
            while not self.closed:
                t = self._recv(1)[0]
                if t == 0:                                 # FramebufferUpdate
                    self._recv(1)
                    for _ in range(struct.unpack(">H", self._recv(2))[0]):
                        x, y, w, h, enc = struct.unpack(">HHHHi", self._recv(12))
                        if enc == 0:
                            data = self._recv(w * h * 4)
                            if w and h:
                                self.fb.paste(Image.frombuffer("RGB", (w, h), data, "raw", "BGRX", 0, 1), (x, y))
                        elif enc == -223:                  # the screen changed size
                            self.w, self.h = w, h
                            self.fb = Image.new("RGB", (w, h))
                    self.version += 1
                    self.request()                         # keep the picture coming
                elif t == 1:                               # colour map (not used with true colour)
                    self._recv(1)
                    _, n = struct.unpack(">HH", self._recv(4))
                    self._recv(n * 6)
                elif t == 2:                               # bell
                    pass
                elif t == 3:                               # clipboard text from the server: kept for the phone
                    self._recv(3)
                    n = struct.unpack(">I", self._recv(4))[0]
                    data = self._recv(n)
                    if n <= 256 * 1024:
                        self.clip = data.decode("latin-1", errors="replace")
                        self.clip_at = time.time()
                else:
                    raise ConnectionError(f"unknown VNC message {t}")
        except Exception:  # noqa: BLE001 - the session ends; the next request opens a new one
            self.close()

    # ---- what the phone uses
    def jpeg(self, width: int = 1280, quality: int = 70) -> bytes:
        self.used = time.time()
        img = self.fb
        if img.width > width > 0:
            img = img.resize((width, round(img.height * width / img.width)), Image.BILINEAR)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=max(30, min(int(quality), 90)))
        return out.getvalue()

    def pointer(self, x: float, y: float, mask: int) -> None:
        self.used = time.time()
        px = max(0, min(self.w - 1, round(x * (self.w - 1))))
        py = max(0, min(self.h - 1, round(y * (self.h - 1))))
        self._send(struct.pack(">BBHH", 5, mask, px, py))

    def set_clipboard(self, text: str) -> None:
        """Put text on the remote computer's clipboard (RFB ClientCutText; Latin-1, which is what RFB carries)."""
        self.used = time.time()
        data = text.encode("latin-1", errors="replace")[:256 * 1024]
        self._send(struct.pack(">BxxxI", 6, len(data)) + data)

    def key(self, keysym: int, down: bool) -> None:
        self.used = time.time()
        self._send(struct.pack(">BBxxI", 4, 1 if down else 0, keysym))

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


class Screens:
    """Opens and reuses one session per screen; closes idle ones."""

    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()
        threading.Thread(target=self._reaper, daemon=True, name="vnc-reaper").start()

    def get(self, key: str, port: int, password: str = "", host: str = "127.0.0.1") -> Session:
        with self.lock:
            s = self.sessions.get(key)
            if s is None or s.closed:
                s = Session(port, password, host)
                self.sessions[key] = s
                time.sleep(0.4)                            # let the first full picture arrive
            return s

    def _reaper(self) -> None:
        while True:
            time.sleep(15)
            with self.lock:
                for k, s in list(self.sessions.items()):
                    if s.closed or time.time() - s.used > IDLE:
                        s.close()
                        self.sessions.pop(k, None)

    def input(self, s: Session, ev: dict[str, Any]) -> None:
        kind = ev.get("type")
        x, y = float(ev.get("x", 0.5)), float(ev.get("y", 0.5))
        if kind == "move":
            s.pointer(x, y, 1 if ev.get("down") else 0)
        elif kind in ("tap", "right", "middle"):
            bit = {"tap": 1, "middle": 2, "right": 4}[kind]
            s.pointer(x, y, 0)
            s.pointer(x, y, bit)
            s.pointer(x, y, 0)
            if ev.get("double"):
                s.pointer(x, y, bit)
                s.pointer(x, y, 0)
        elif kind == "scroll":
            bit = 8 if float(ev.get("dy", 0)) < 0 else 16
            for _ in range(max(1, min(10, abs(int(ev.get("dy", 1)))))):
                s.pointer(x, y, bit)
                s.pointer(x, y, 0)
        elif kind == "key":
            mods = [KEYS[m] for m in ev.get("mods") or [] if m in KEYS]
            name = str(ev.get("key", ""))
            sym = KEYS.get(name.lower()) or (ord(name) if len(name) == 1 else 0)
            if not sym:
                return
            for m in mods:
                s.key(m, True)
            s.key(sym, True)
            s.key(sym, False)
            for m in reversed(mods):
                s.key(m, False)
        elif kind == "clipboard":
            s.set_clipboard(str(ev.get("text", "")))
        elif kind == "text":
            for ch in str(ev.get("text", ""))[:500]:
                sym = 0xFF0D if ch == "\n" else (ord(ch) if ord(ch) < 256 else 0x01000000 + ord(ch))
                s.key(sym, True)
                s.key(sym, False)
