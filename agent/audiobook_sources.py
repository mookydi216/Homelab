"""Audiobook sources besides Prowlarr's torrent sites (owner, 2026-11-24: "add AudioBook Bay and LibriVox").

Neither is in Prowlarr's catalogue (AudioBook Bay was dropped from it; LibriVox is not a torrent site), so the
agent asks them itself and merges the rows into the app's Audiobooks search (routes_arr.prowlarr_search):

- AudioBook Bay: its search page; Grab reads the book's page for the info hash + trackers and hands the magnet to
  qBittorrent (category "books", like every audiobook torrent).
- LibriVox: free public-domain recordings, official JSON API; Grab downloads the zip into
  ~/Books/Audiobooks/<title>/ as "NN - <title>.mp3" parts, which audio_join turns into one audiobook.

Rows use the same shape as arr.Arr.find; `link` stays on the server ("abb:<path>" / "librivox:<zip url>").
"""
from __future__ import annotations

import html
import json
import re
import shutil
import threading
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

ABB_HOSTS = ("https://audiobookbay.lu", "https://audiobookbay.is", "https://theaudiobookbay.se")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/128.0"}
TIMEOUT = 10
DEST = Path.home() / "Books" / "Audiobooks"


def _get(url: str, timeout: float = TIMEOUT) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:   # noqa: S310 - fixed https sites above
        return r.read(3 * 1024 * 1024).decode("utf-8", "replace")


def _size(text: str) -> int:
    m = re.search(r"([\d.,]+)\s*(KB|MB|GB|TB)s?", text, re.I)
    if not m:
        return 0
    n = float(m.group(1).replace(",", ""))
    return int(n * 1024 ** {"KB": 1, "MB": 2, "GB": 3, "TB": 4}[m.group(2).upper()])


# --------------------------------------------------------------------------- AudioBook Bay
def abb_search(q: str) -> list[dict[str, Any]]:
    for host in ABB_HOSTS:
        try:
            # lower case: a capital letter makes the site redirect to its front page (the newest uploads)
            page = _get(f"{host}/?s={urllib.parse.quote_plus(q[:100].lower())}&tt=1")
        except OSError:
            continue
        rows = []
        for block in page.split('<div class="post">')[1:30]:
            m = re.search(r'<h2><a href="(/abss/[^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not m:
                continue
            text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", block)))
            size = re.search(r"File Size:\s*([\d.,]+\s*[KMGT]Bs?)", text)
            fmt = re.search(r"Format:\s*([A-Za-z0-9]+)", text)
            rows.append({"title": html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
                         + (f" [{fmt.group(1)}]" if fmt else ""),
                         "size": _size(size.group(1)) if size else 0, "seeders": None, "leechers": None,
                         "indexer": "AudioBook Bay", "age_days": None, "protocol": "torrent",
                         "categories": ["Audio/Audiobook"], "link": "abb:" + host + m.group(1)})
        # never list the front page as results: every row must share a real word with the search
        words = {w for w in re.findall(r"[a-z0-9']+", q.lower()) if len(w) > 2 and w not in {"the", "and", "book"}}
        return [r for r in rows if not words or words & set(re.findall(r"[a-z0-9']+", r["title"].lower()))]
    return []


def abb_magnet(link: str) -> str:
    """The magnet for an "abb:" row: info hash + trackers from the book's page."""
    url = link[len("abb:"):]
    if not url.startswith(ABB_HOSTS):
        raise ValueError("not an AudioBook Bay link")
    page = _get(url, 20)
    h = re.search(r"<td>([0-9a-fA-F]{40})</td>", page)
    if not h:
        raise ValueError("AudioBook Bay did not show this book's info hash")
    title = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    name = html.unescape(re.sub(r"<[^>]+>", "", title.group(1))).strip() if title else ""
    trackers = list(dict.fromkeys(re.findall(r"((?:udp|https?)://[^<\"'\s]+/announce)", page)))[:12]
    return "magnet:?xt=urn:btih:" + h.group(1).lower() + ("&dn=" + urllib.parse.quote(name) if name else "") + \
        "".join("&tr=" + urllib.parse.quote(t, safe="") for t in trackers)


# --------------------------------------------------------------------------- LibriVox
def librivox_search(q: str) -> list[dict[str, Any]]:
    words = re.sub(r"[^\w\s']", " ", q).split()
    if not words:
        return []
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    # the API matches a title prefix ("^") or an author's last name; try the title, then each longer word as author
    tries = [("title", "^" + " ".join(words[:6]))] + [("author", w) for w in words if len(w) > 3][:2]
    for field, value in tries:
        try:
            data = json.loads(_get("https://librivox.org/api/feed/audiobooks?" + urllib.parse.urlencode(
                {field: value, "format": "json", "limit": 20, "extended": 1})))
        except (OSError, ValueError):
            continue
        for b in (data.get("books") or []) if isinstance(data, dict) else []:
            z = str(b.get("url_zip_file") or "")
            if not z.startswith("https://") or z in seen:
                continue
            seen.add(z)
            authors = ", ".join(f"{a.get('first_name', '')} {a.get('last_name', '')}".strip() for a in b.get("authors") or [])
            rows.append({"title": f"{b.get('title', '').strip()} - {authors} (LibriVox, free)".replace(" -  (", " ("),
                         "size": 0, "seeders": None, "leechers": None, "indexer": "LibriVox", "age_days": None,
                         "protocol": "http", "categories": ["Audio/Audiobook"],
                         "duration": str(b.get("totaltime") or ""), "link": "librivox:" + z})
        if rows:
            break
    return rows


_jobs: dict[str, str] = {}


def librivox_get(link: str, title: str) -> str:
    """Start downloading a LibriVox zip into the books folder (background); returns the folder it goes to."""
    url = link[len("librivox:"):]
    host = urllib.parse.urlparse(url).hostname or ""
    if not (host == "librivox.org" or host == "archive.org" or host.endswith((".librivox.org", ".archive.org"))):
        raise ValueError("not a LibriVox download")
    name = re.sub(r"\s*\(LibriVox, free\)\s*$", "", title).split(" - ")[0]
    safe = re.sub(r'[\\/:*?"<>|]+', " ", name).strip()[:120] or "LibriVox audiobook"
    folder = DEST / safe
    if _jobs.get(url) == "running":
        return str(folder)
    _jobs[url] = "running"

    def run() -> None:
        tmp = folder.with_name(folder.name + ".zip.part")
        try:
            folder.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as out:  # noqa: S310
                shutil.copyfileobj(r, out, 1024 * 1024)
            folder.mkdir(exist_ok=True)
            with zipfile.ZipFile(tmp) as z:
                mp3s = sorted((i for i in z.infolist() if i.filename.lower().endswith(".mp3") and not i.is_dir()),
                              key=lambda i: i.filename)
                for n, info in enumerate(mp3s, 1):   # "01 - Title.mp3": audio_join makes one audiobook of them
                    with z.open(info) as src, open(folder / f"{n:02d} - {safe}.mp3", "wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
            _jobs[url] = "done"
        except Exception as e:  # noqa: BLE001
            _jobs[url] = f"failed: {e}"
        finally:
            tmp.unlink(missing_ok=True)

    threading.Thread(target=run, name="librivox", daemon=True).start()
    return str(folder)
