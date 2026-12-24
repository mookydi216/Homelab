"""Session-theft detection for web sessions.

A web session token is bound to what the browser looked like when it was first used: its User-Agent and language
headers, the country and network the request came from, and (if a reverse proxy supplies them) the TLS cipher /
JA3 fingerprint and the network's ASN. A token replayed from a different browser or a different network is cut at
once. Changes that happen on honest journeys (a phone moving between Wi-Fi and mobile data inside one country)
only add to a score; the token dies when the score reaches the limit.

Headers read (all optional): User-Agent, Accept-Language, Sec-CH-UA, Sec-CH-UA-Platform, CF-IPCountry,
CF-Connecting-IP, and any of X-ASN / CF-IPASN, X-TLS-Cipher / X-TLS-JA3 if your proxy sets them.
"""

from __future__ import annotations

import hashlib
import ipaddress
import time
from typing import Any, Mapping

HARD = 10  # one of these alone ends the session
LIMIT = 3

ASN_HEADERS = ("x-asn", "cf-ipasn", "cf-asn")
TLS_HEADERS = ("x-tls-ja3", "x-tls-cipher", "cf-tls-cipher")


def _h(v: str) -> str:
    return hashlib.sha256(v.encode("utf-8", "ignore")).hexdigest()[:16]


def _net(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    return str(ipaddress.ip_network(f"{ip}/{24 if a.version == 4 else 48}", strict=False))


def fingerprint(headers: Mapping[str, str], ip: str) -> dict[str, str]:
    """`headers` keys must be lower-case."""
    first = lambda names: next((headers[n] for n in names if headers.get(n)), "")  # noqa: E731
    return {"ua": _h(headers.get("user-agent", "")), "lang": _h(headers.get("accept-language", "")),
            "ch": _h(headers.get("sec-ch-ua", "") + "|" + headers.get("sec-ch-ua-platform", "")),
            "country": headers.get("cf-ipcountry", ""), "asn": first(ASN_HEADERS), "tls": first(TLS_HEADERS),
            "ip": ip, "net": _net(ip)}


def compare(old: dict[str, str], new: dict[str, str]) -> tuple[int, list[str]]:
    """(score, reasons). A field only counts if both sides have it."""
    score, why = 0, []

    def both(k: str) -> bool:
        return bool(old.get(k) and new.get(k))

    if old["ua"] != new["ua"]:
        score += HARD
        why.append("different browser")
    if both("tls") and old["tls"] != new["tls"]:
        score += HARD
        why.append("different TLS fingerprint")
    if both("country") and old["country"] != new["country"]:
        score += HARD
        why.append(f"country changed {old['country']} -> {new['country']}")
    if both("asn") and old["asn"] != new["asn"]:
        score += 3
        why.append(f"network provider changed (AS{old['asn']} -> AS{new['asn']})")
    elif old["net"] != new["net"] and not both("asn"):
        score += 1
        why.append("different network address")
    if old["ch"] != new["ch"]:
        score += 2
        why.append("browser details changed")
    if old["lang"] != new["lang"]:
        score += 1
        why.append("language settings changed")
    return score, why


class Guard:
    def __init__(self, limit: int = LIMIT, enabled: bool = True) -> None:
        self.limit, self.enabled = limit, enabled
        self._bound: dict[str, dict[str, str]] = {}
        self.events: list[dict[str, Any]] = []

    def check(self, token: str, headers: Mapping[str, str], ip: str, who: str = "") -> list[str] | None:
        """None = fine. A list of reasons = the session must be cut."""
        if not self.enabled:
            return None
        fp = fingerprint(headers, ip)
        old = self._bound.get(token)
        if old is None:
            self._bound[token] = fp
            return None
        score, why = compare(old, fp)
        if score >= self.limit:
            self._bound.pop(token, None)
            self.events = (self.events + [{"t": int(time.time()), "who": who, "ip": ip, "why": why}])[-20:]
            return why
        if old["net"] != fp["net"]:
            old["net"], old["ip"] = fp["net"], fp["ip"]  # an honest move: follow it, so only a *further* jump counts
        return None

    def forget(self, token: str) -> None:
        self._bound.pop(token, None)

    def recent(self, within: int = 3600) -> list[dict[str, Any]]:
        return [e for e in self.events if e["t"] > time.time() - within]


# --------------------------------------------------------------------------- status helpers
def risk_word(score: int) -> str:
    """A plain risk word from a session fingerprint mismatch score."""
    s = int(score or 0)
    return "clear" if s <= 0 else "low" if s < LIMIT else "high"


def verdict_word(reasons: list[str] | None) -> str:
    """A plain word for a session check: fine or cut."""
    return "cut" if reasons else "fine"


def reasons_text(reasons: list[str] | None) -> str:
    """Join a session-cut reason list into readable text, or 'no concerns'."""
    r = reasons or []
    return "; ".join(str(x) for x in r) if r else "no concerns"


def event_line(event: dict[str, Any]) -> str:
    """One line for a session-theft event: who, where and why."""
    e = event or {}
    return f"{e.get('who') or 'unknown'} - {e.get('ip') or '?'} - {reasons_text(e.get('why'))}"


def guard_summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for cut sessions: count and distinct addresses."""
    rows = events or []
    ips = sorted({str(e.get("ip")) for e in rows if e.get("ip")})
    return {"cut": len(rows), "addresses": ips,
            "text": f"{len(rows)} session{'s' if len(rows) != 1 else ''} cut"}
