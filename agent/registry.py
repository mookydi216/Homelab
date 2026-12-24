"""Pure helpers for model / Docker image search (2026-11-30): parsers and the image-name guard. No server imports."""

from __future__ import annotations

import html
import re
import urllib.request
from typing import Any

UA = "Mozilla/5.0 (compatible; Homelab/1.0)"
_IMAGE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*){0,2}(?::[\w][\w.-]{0,127})?$")


def _get(url: str, timeout: float = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed public hosts
        return r.read(3 << 20).decode("utf-8", "replace")


def parse_ollama(page: str, limit: int = 20) -> list[dict[str, Any]]:
    """Rows from ollama.com/search: one <li> per model with a /library/<name> link."""
    out: list[dict[str, Any]] = []
    for block in re.split(r"<li[\s>]", page)[1:]:
        m = re.search(r'href="/library/([^"/?#]+)"', block)
        if not m:
            continue
        name = html.unescape(m.group(1))
        desc = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        pulls = re.search(r'title="([\d,]+) downloads"', block)
        upd = re.search(r'title="Updated ([^"]+)"', block)
        tags = re.findall(r'<span\s+class="[^"]*rounded-md[^"]*"[^>]*>\s*([a-z0-9.\-]+)\s*</span>', block)
        out.append({"name": name, "description": re.sub(r"\s+", " ", html.unescape(re.sub("<[^>]+>", "", desc.group(1)))).strip()[:200] if desc else "",
                    "pulls": pulls.group(1) if pulls else "", "tags": tags[:6], "updated": upd.group(1) if upd else ""})
        if len(out) >= limit:
            break
    return out


def parse_hub(data: dict[str, Any], limit: int = 20) -> list[dict[str, Any]]:
    out = []
    for r in (data.get("results") or [])[:limit]:
        name = str(r.get("repo_name") or "")
        if not name:
            continue
        out.append({"name": name, "description": str(r.get("short_description") or "")[:200],
                    "stars": int(r.get("star_count") or 0), "pulls": int(r.get("pull_count") or 0),
                    "official": bool(r.get("is_official"))})
    return out


