"""M2 #7 research notes: a topic -> a short note (summary, link, related terms) from Wikipedia's free API. No key, read-only, nothing private is sent
(only the topic words). The route (routes_assistant_tools.py) writes the note under Notes/Research/ so Find anything and the memory search see it."""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any, Callable

API = "https://en.wikipedia.org/api/rest_v1/page/summary/"
SEARCH = "https://en.wikipedia.org/w/api.php?action=opensearch&limit=5&format=json&search="


def _get(url: str) -> Any:  # noqa: ANN401
    req = urllib.request.Request(url, headers={"User-Agent": "HomelabAssistant/1.0 (personal server)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https wikipedia host
        return json.loads(r.read(1_000_000).decode("utf-8", "replace"))


def lookup(topic: str, get: Callable[[str], Any] = _get) -> dict[str, Any]:
    """{title, summary, url, related[]} or raises LookupError when Wikipedia has nothing."""
    topic = " ".join(topic.split())[:120]
    if len(topic) < 2:
        raise LookupError("name a topic")
    hits = get(SEARCH + urllib.parse.quote(topic))
    titles = list(hits[1]) if isinstance(hits, list) and len(hits) > 1 else []
    if not titles:
        raise LookupError(f"nothing found for '{topic}'")
    page = get(API + urllib.parse.quote(titles[0].replace(" ", "_")))
    summary = str(page.get("extract") or "").strip()
    if not summary:
        raise LookupError(f"'{titles[0]}' has no summary")
    return {"title": str(page.get("title") or titles[0]), "summary": summary[:1500],
            "url": str(((page.get("content_urls") or {}).get("desktop") or {}).get("page") or ""), "related": titles[1:5]}


def markdown(topic: str, info: dict[str, Any], day: str) -> str:
    lines = [f"# {info['title']}", "", f"Research note · {day} · asked as: {topic}", "", info["summary"], ""]
    if info.get("related"):
        lines += ["## Related", ", ".join(info["related"]), ""]
    if info.get("url"):
        lines += [f"Source: {info['url']} (Wikipedia, CC BY-SA)"]
    return "\n".join(lines) + "\n"


def file_name(title: str) -> str:
    return re.sub(r"[^\w .,()&-]", "_", title).strip()[:80] + ".md"
