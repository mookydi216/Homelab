"""Dead links in saved pages (2026-12-19, owner's pick): is the saved address itself still there, and which links in it are gone.
A link only counts as dead on a clear answer (404, 410, the site no longer exists) twice, a day apart - not when a site is
slow or blocks programs."""

from __future__ import annotations

import html
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pages

PER_PAGE, PER_RUN = 40, 600


def links(page: str, own: str) -> list[str]:
    """The web addresses a page links to (not to itself), each once."""
    seen: dict[str, None] = {}
    for m in re.finditer(r"""<a\b[^>]*?\shref\s*=\s*(?:"([^"]*)"|'([^']*)')""", page, re.I):
        try:
            u = urllib.parse.urljoin(own, html.unescape(m[1] or m[2] or "").strip()).split("#")[0]
        except ValueError:   # a mistyped address in the page ("http://[x")
            continue
        if u.startswith(("http://", "https://")) and u.rstrip("/") != own.split("#")[0].rstrip("/"):
            seen.setdefault(u)
    return list(seen)[:PER_PAGE]


def probe(url: str) -> str:
    """"" = there (or unsure), else why it is gone."""
    try:
        pages.check_url(url)            # never a private address
    except ValueError:                  # private, no such host, or not a proper address
        try:
            socket.getaddrinfo(urllib.parse.urlsplit(url).hostname or "", 443)
        except socket.gaierror as g:
            return "the site no longer exists" if g.errno == socket.EAI_NONAME else ""
        except (OSError, ValueError):
            pass
        return ""
    for method in ("HEAD", "GET"):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method=method, headers={"User-Agent": "Mozilla/5.0 (link check)"}), timeout=12):
                return ""
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                if method == "GET":
                    return f"gone ({e.code})"
                continue
            if method == "HEAD" and e.code in (403, 405, 501):
                continue
            return ""
        except Exception:  # noqa: BLE001 - slow, blocked, odd certificate: not proof
            return ""
    return ""


def check(root: Path, old: dict[str, Any], now: float | None = None, look: Any = probe) -> dict[str, Any]:
    """{url: {why, first, last}} of links that did not answer plus the rows for the page."""
    now = now or time.time()
    wanted: dict[str, list[dict[str, Any]]] = {}
    for meta in sorted(root.glob("*/*.json"), key=lambda p: -p.stat().st_mtime):
        try:
            m = json.loads(meta.read_text())
            found = [m["url"], *links(meta.with_suffix(".html").read_text(errors="replace"), m["url"])]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        for u in found:
            if len(wanted) < PER_RUN or u in wanted:
                wanted.setdefault(u, []).append({"title": m.get("title") or m["url"], "own": u == m["url"]})
    with ThreadPoolExecutor(8) as pool:
        got = dict(zip(wanted, pool.map(look, wanted)))
    bad = {u: {"why": w, "first": (old.get(u) or {}).get("first", now), "last": now} for u, w in got.items() if w}
    rows = [{"url": u, "why": b["why"], "page": wanted[u][0]["title"], "kind": "The saved page itself is gone from the web; your copy stays." if any(x["own"] for x in wanted[u]) else "Link in: " + wanted[u][0]["title"]}
            for u, b in bad.items() if now - b["first"] > 72000]
    return {"bad": bad, "rows": sorted(rows, key=lambda r: not r["kind"].startswith("The saved")), "checked": len(wanted)}
