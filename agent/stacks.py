"""Stacks - the lightweight Anna's Archive download queue running in Docker on port 7788.

When it is connected (Server > Integrations, or `agent.py integrations-import ~/services/integrations.env`)
the Books page hands search results to Stacks instead of downloading them itself: Stacks rotates mirrors,
uses FlareSolverr for browser checks, resumes partial downloads and files finished books straight into ~/Books,
which the normal library scan then picks up. Without Stacks the original direct download still works.

API: X-API-Key auth, POST /api/queue/add {md5, source}, GET /api/status.
"""

from __future__ import annotations

import re
import urllib.error
from typing import Any

from integrations import Http, short_error
from smart import integrations

MD5 = re.compile(r"\b([0-9a-fA-F]{32})\b")


def md5_from(value: str) -> str:
    """Pull an Anna's Archive content hash out of a /md5/<hash> link (or a bare hash)."""
    m = MD5.search(str(value or ""))
    return m.group(1).lower() if m else ""


def connected() -> bool:
    c = integrations.get("stacks")
    return bool(c and c.get("url") and c.get("api_key"))


def client() -> Http:
    c = integrations.get("stacks") or {}
    return Http(str(c.get("url") or ""), {"X-API-Key": str(c.get("api_key") or "")}, timeout=12)


def add(value: str, source: str = "homelab") -> dict[str, Any]:
    """Queue a book by md5 (or a /md5/<hash> URL). Returns {md5, message}; raises with a friendly error."""
    c = integrations.get("stacks") or {}
    if not c.get("url") or not c.get("api_key"):
        raise ValueError("Stacks is not connected (Server > Integrations)")
    digest = md5_from(value)
    if not digest:
        raise ValueError("that is not an Anna's Archive md5 link")
    try:
        result = client().call("/api/queue/add", {"md5": digest, "source": source})
    except (OSError, urllib.error.URLError) as e:
        raise RuntimeError(f"Stacks didn't answer ({short_error(e)})") from None
    if not isinstance(result, dict) or not result.get("success"):
        detail = result.get("message") or result.get("error") if isinstance(result, dict) else ""
        raise RuntimeError(f"Stacks refused the download: {detail or 'unknown error'}")
    return {"md5": digest, "message": str(result.get("message") or "Added to the download queue")}


def status() -> dict[str, Any]:
    """Small status summary for the Integrations page / troubleshooting."""
    if not connected():
        return {"connected": False}
    try:
        s = client().call("/api/status")
    except (OSError, urllib.error.URLError) as e:
        return {"connected": True, "ok": False, "error": short_error(e)}
    return {"connected": True, "ok": True, "queue_size": s.get("queue_size", 0), "paused": s.get("paused", False),
            "current": (s.get("current") or {}).get("title") if isinstance(s.get("current"), dict) else s.get("current")}
