"""A Pi-hole style DNS blocker (R14): the phone sends its DNS questions here (through the encrypted channel)
and the server answers - blocked names get 0.0.0.0 / ::, everything else is looked up at the upstream resolver.

Block lists are plain `hosts` files or one-domain-per-line lists, fetched from the URLs in config.toml
`[dns] lists = [...]` (default: StevenBlack's unified hosts). The owner's own `deny` / `allow` lists win.
"""

from __future__ import annotations

import socket
import struct
import threading
import time
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

import jsonfile

DEFAULT_LISTS = ["https://raw.githubusercontent.com/StevenBlack/hosts/master/hosts"]
SINK = {"0.0.0.0", "127.0.0.1", "::", "::1", "0"}
CACHE_SECONDS = 120
MAX_CACHE = 4096
MAX_TOP = 5000


def parse_hosts(text: str) -> set[str]:
    """Domains from a hosts file (`0.0.0.0 ads.example`) or a plain list (`ads.example`)."""
    out: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip().lower()
        if not line:
            continue
        parts = line.split()
        names = parts[1:] if len(parts) > 1 and (parts[0] in SINK or parts[0][0].isdigit()) else parts[:1]
        for n in names:
            n = n.strip(".")
            if n and n != "localhost" and "." in n and n.replace(".", "").replace("-", "").replace("_", "").isalnum():
                out.add(n)
    return out


def question(packet: bytes) -> tuple[str, int, int, int] | None:
    """(name, type, class, end offset of the question) of a DNS query, or None if it is not a plain query."""
    if len(packet) < 17 or packet[2] & 0x80 or struct.unpack(">H", packet[4:6])[0] != 1:
        return None
    labels, i = [], 12
    while True:
        if i >= len(packet):
            return None
        n = packet[i]
        if n == 0:
            i += 1
            break
        if n & 0xC0 or i + 1 + n > len(packet):
            return None
        labels.append(packet[i + 1:i + 1 + n].decode("ascii", "replace").lower())
        i += 1 + n
    if i + 4 > len(packet):
        return None
    qtype, qclass = struct.unpack(">HH", packet[i:i + 4])
    return ".".join(labels), qtype, qclass, i + 4


def blocked_answer(query: bytes, qend: int, qtype: int) -> bytes:
    """The reply for a blocked name: 0.0.0.0 for A, :: for AAAA, an empty answer for the rest."""
    head = query[:2] + struct.pack(">H", 0x8180) + struct.pack(">HHHH", 1, 1 if qtype in (1, 28) else 0, 0, 0)
    out = head + query[12:qend]
    if qtype == 1:
        out += b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + bytes(4)
    elif qtype == 28:
        out += b"\xc0\x0c" + struct.pack(">HHIH", 28, 1, 60, 16) + bytes(16)
    return out


class DnsFilter:
    def __init__(self, folder: Path, lists: list[str] | None = None, upstream: str = "1.1.1.1", enabled: bool = True) -> None:
        self.folder, self.lists, self.upstream, self.enabled = folder, list(lists if lists is not None else DEFAULT_LISTS), upstream, enabled
        self.blocked: set[str] = set()
        self.allow: set[str] = set()
        self.deny: set[str] = set()
        self.stats = {"queries": 0, "blocked": 0, "since": int(time.time())}
        self.top: Counter[str] = Counter()
        self._cache: dict[tuple[str, int], tuple[float, bytes]] = {}
        self._lock = threading.Lock()
        self.load_local()

    # -- lists
    def _read(self, name: str) -> set[str]:
        try:
            return parse_hosts((self.folder / name).read_text(encoding="utf-8"))
        except OSError:
            return set()

    def load_local(self) -> None:
        self.allow, self.deny = self._read("dns-allow.txt"), self._read("dns-deny.txt")
        cached = self._read("dns-blocklist.txt")
        if cached:
            self.blocked = cached

    def update_lists(self, timeout: float = 30) -> int:
        """Download the block lists; returns how many domains are blocked now. Keeps the old list if it fails."""
        got: set[str] = set()
        for url in self.lists:
            if not url.startswith("https://"):
                continue
            try:
                with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 - https only
                    got |= parse_hosts(r.read(40_000_000).decode("utf-8", "replace"))
            except OSError:
                continue
        if got:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.folder / "dns-blocklist.tmp"
            tmp.write_text("\n".join(sorted(got)), encoding="utf-8")
            tmp.replace(self.folder / "dns-blocklist.txt")
            self.blocked = got
        return len(self.blocked)

    def edit(self, kind: str, domain: str, add: bool) -> None:
        """The owner's own lists: `allow` (never block) and `deny` (always block)."""
        domain = domain.strip().lower().strip(".")
        if kind not in ("allow", "deny") or not parse_hosts(domain):
            raise ValueError("a domain like ads.example.com")
        s = self.allow if kind == "allow" else self.deny
        s.add(domain) if add else s.discard(domain)
        jsonfile.write(self.folder / f"dns-{kind}.txt", "\n".join(sorted(s)))
        self._cache.clear()

    def is_blocked(self, name: str) -> bool:
        """The name or any parent domain is listed (ads.tracker.example is caught by tracker.example)."""
        parts = name.split(".")
        for i in range(len(parts) - 1):
            d = ".".join(parts[i:])
            if d in self.allow:
                return False
            if d in self.deny or d in self.blocked:
                return True
        return False

    # -- answering
    def answer(self, query: bytes) -> bytes | None:
        q = question(query)
        if q is None:
            return None
        name, qtype, _qclass, qend = q
        self.stats["queries"] += 1
        if self.enabled and self.is_blocked(name):
            self.stats["blocked"] += 1
            self.top[name] += 1
            if len(self.top) > MAX_TOP:      # trackers make up endless sub-domains: forget the rare ones
                self.top = Counter(dict(self.top.most_common(MAX_TOP // 5)))
            return blocked_answer(query, qend, qtype)
        key = (name, qtype)
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] > time.time():
            return query[:2] + hit[1][2:]
        reply = self._forward(query)
        if reply and len(reply) > 12 and (reply[3] & 0x0F) == 0:
            with self._lock:
                if len(self._cache) > MAX_CACHE:
                    self._cache.clear()
                self._cache[key] = (time.time() + CACHE_SECONDS, reply)
        return reply

    def _forward(self, query: bytes) -> bytes | None:
        """The upstream resolver first, a second public one if it doesn't answer (a lost packet must not look like "no internet")."""
        for host in dict.fromkeys((self.upstream, "8.8.8.8")):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.settimeout(2)
                    s.sendto(query, (host, 53))
                    data, _ = s.recvfrom(4096)
                    return data
            except OSError:
                continue
        return None

    def summary(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "domains": len(self.blocked), **self.stats,
                "top": [{"d": d, "n": n} for d, n in self.top.most_common(15)],
                "allow": sorted(self.allow), "deny": sorted(self.deny)}

    def rate(self, now: float | None = None) -> float:
        """Average DNS queries per hour since counting started (0.0 before the first query)."""
        secs = max(1.0, (time.time() if now is None else now) - self.stats.get("since", 0))
        return round(self.stats.get("queries", 0) * 3600 / secs, 1)

    def percent_blocked(self) -> float:
        """Share of queries that were blocked, 0-100 (0.0 before the first query)."""
        q = self.stats.get("queries", 0)
        return round(100 * self.stats.get("blocked", 0) / q, 1) if q else 0.0

    def check(self, name: str) -> dict[str, Any]:
        """Explain what would happen to one domain ('blocked' via which list / 'allowed'), for a settings test box."""
        d = str(name or "").strip().lower().strip(".")
        if not d or "." not in d:
            raise ValueError("a domain like ads.example.com")
        if d in self.allow:
            return {"domain": d, "blocked": False, "why": "on your allow list"}
        if d in self.deny:
            return {"domain": d, "blocked": True, "why": "on your deny list"}
        if self.enabled and self.is_blocked(d):
            return {"domain": d, "blocked": True, "why": "on a block list"}
        return {"domain": d, "blocked": False, "why": "not blocked" if self.enabled else "blocking is off"}
