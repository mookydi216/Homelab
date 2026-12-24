"""Extra manga catalogs beyond MangaDex (owner request 2026-11-29).

Every external series/chapter id is namespaced (`source:id`) so it can live in the same
`manga.json` shelf as MangaDex without ever being sent to MangaDex's API. A source is only
listed here when its search, chapter list and page images have been checked from this server.
Search failures are skipped, not fatal; one bad site never breaks MangaDex or the other catalogs.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import threading
import time
import urllib.parse
from typing import Any

from bs4 import BeautifulSoup

import requests

UA = "Mozilla/5.0 (compatible; HomelabManga/1.0; +local library)"

SOURCES: dict[str, dict[str, str]] = {
    "weebcentral": {"name": "Weeb Central", "base": "https://weebcentral.com"},
    "mangakatana": {"name": "MangaKatana", "base": "https://mangakatana.com"},
    "mangapill": {"name": "MangaPill", "base": "https://mangapill.com"},
    "mangatown": {"name": "MangaTown", "base": "https://www.mangatown.com"},
    "mangahere": {"name": "MangaHere", "base": "https://www.mangahere.cc"},
    "asura": {"name": "Asura Scans", "base": "https://asurascans.com"},
    # 2026-12-20 (owner): five more. MangaFire and Comix were asked for too, but both refuse every request that lacks a
    # token made by their own scrambled player script; that lock is not worked around here.
    "atsu": {"name": "Atsu", "base": "https://atsu.moe"},
    "kingofshojo": {"name": "King of Shojo", "base": "https://kingofshojo.com"},
    "mangahub": {"name": "MangaHub", "base": "https://mangahub.io"},
    "roliascan": {"name": "Roliascan", "base": "https://roliascan.com"},
    "cocomic": {"name": "Cocomic", "base": "https://cocomic.co"},
}
# Sites whose page order is checked before anything is saved (manga._ordered_pages).
# 2026-12-22 (owner: "Kuma Kuma Kuma Bear pages aren't in the correct places"): the chapters saved from Atsu on 2026-12-20 to
# 12-22 had their pages mixed up. Why is not known. On 2026-12-23 its page lists were right in all 16 chapters compared.
# Owner, 2026-12-23: "don't just block the atsu site if it is a good source" - so it is used like the others, with the check.
BAD_ORDER = {"atsu"}
SOURCE_NAMES = {key: value["name"] for key, value in SOURCES.items()}
# Image hosts seen on the catalogs' own pages. Nothing else is ever accepted as a page image.
IMAGE_HOSTS = {
    "weebcentral.com", "official.lowee.us", "temp.compsci88.com",
    "mangakatana.com", "i0.mangakatana.com", "i1.mangakatana.com", "i2.mangakatana.com",
    "mangapill.com", "cdn.readdetectiveconan.com",
    "zjcdn.mangahere.org", "zjcdn.mangatown.com", "fmcdn.mangahere.com", "fmcdn.mangatown.com",
    "cdn.asurascans.com",
    "i.ibb.co",      # 2026-12-20: King of Shojo keeps its older chapters and covers there
}


# 2026-12-01 (owner: series with missing chapters): Weeb Central moves its scans between image servers
# (official.lowee.us, temp.compsci88.com, now scans.lastation.us). A page on a new host was dropped and the whole
# chapter counted as "no pages". Any https subdomain of these image domains is a page image too.
IMAGE_DOMAINS = ("lowee.us", "compsci88.com", "lastation.us", "mangakatana.com", "mangahere.org", "mangatown.com",
                 "mangahere.com", "asurascans.com",
                 "atsu.moe", "kingofshojo.com", "mghcdn.com", "roliascan.com", "roliascan.org", "mangataro.yachts",
                 "cocomic.co")


# 2026-12-06 (owner): skip the sites' "Mature content warning" pages. The owner can turn this off in the Manga
# settings (`[manga] mature = false`); then adult series stay behind the sites' own warning and are left out.
MATURE = True
_ADULT_COOKIES = {"mangahere": {"isAdult": "1"}, "mangatown": {"isAdult": "1"}}

# 2026-12-06 (owner screenshots): a MangaKatana search that matched one title exactly jumps straight to that series'
# page, and the old scraper listed every link on it ("Facebook", "Twitter", "First Chapter"). Rows and descriptions
# that are site furniture, not a series, are dropped here.
_JUNK_TITLES = {
    "facebook", "twitter", "reddit", "discord", "instagram", "pinterest", "tumblr", "share", "tweet", "home",
    "first chapter", "last chapter", "latest chapter", "read now", "read first", "login", "log in", "sign up",
    "register", "next", "previous", "more", "bookmark", "mature content warning", "warning", "manga list",
}
_JUNK_DESC = [re.compile(p, re.I) for p in (
    r"click images below", r"turn to right direction", r"discontinue supporting manhwa", r"removed all manhwas",
    r"read your favorite mangas online", r"login with facebook", r"mature content warning",
    r"manga chapters for free", r"you could read the latest and hottest", r"sign up with your facebook",
)]


def junk_title(title: str) -> bool:
    t = _clean(title).casefold().strip(" .:!-")
    return len(t) < 2 or t in _JUNK_TITLES


def clean_desc(text: str) -> str:
    """A real synopsis, or "" when the text is a site banner / login box / adult warning."""
    t = _clean(text)
    t = re.sub(r"\s*(?:\.\.\.\s*)?(?:more|less|show more|read more)\s*$", "", t, flags=re.I).strip()
    if not t or any(p.search(t) for p in _JUNK_DESC):
        return ""
    return t


def norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(title or "").casefold()).strip()


def relevance(query: str, title: str) -> float:
    """2 = same title, 1.5 = the query is inside the title, else the share of query words found."""
    q, t = norm_title(query), norm_title(title)
    if not q or not t:
        return 0.0
    if q == t:
        return 2.0
    if q in t:
        return 1.5
    qs, ts = set(q.split()) - _STOP, set(t.split()) - _STOP
    qs = qs or set(q.split())
    return len(qs & ts) / max(1, len(qs))


_STOP = {"a", "an", "the", "of", "for", "to", "in", "on", "and", "no", "wa", "ga", "ni", "de", "wo", "to", "na", "mo"}
MIN_RELEVANCE = 0.6   # the sites' own search ORs the words ("Bus for Two" listed "Tea for Two"); keep real matches


def _https(url: str) -> str:
    u = str(url or "").strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[7:]
    return u


def image_host_ok(host: str) -> bool:
    h = str(host or "").lower().rstrip(".")
    return h in IMAGE_HOSTS or any(h == d or h.endswith("." + d) for d in IMAGE_DOMAINS)


class SourceError(Exception):
    """A friendly source outage or parsing failure."""


def make_id(source: str, sid: str) -> str:
    return f"{source}:{str(sid).strip()}"


def split_id(mid: str) -> tuple[str, str] | None:
    text = str(mid or "").strip()
    if ":" not in text:
        return None
    source, sid = text.split(":", 1)
    if source not in SOURCES or not sid:
        return None
    return source, sid


def is_external(mid: str) -> bool:
    return split_id(mid) is not None


def referer_for(url: str) -> str:
    """A page/image URL's own site is the Referer, so a CDN image is not fetched anonymously."""
    host = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    if host.endswith("mangakatana.com"):
        return SOURCES["mangakatana"]["base"] + "/"
    if host.endswith("mangapill.com") or host.endswith("readdetectiveconan.com"):
        return SOURCES["mangapill"]["base"] + "/"
    if host.endswith("mangatown.com") or host.endswith("zjcdn.mangatown.com"):
        return SOURCES["mangatown"]["base"] + "/"
    if host.endswith("mangahere.cc") or host.endswith("mangahere.org") or host.endswith("mangahere.com"):
        return SOURCES["mangahere"]["base"] + "/"
    if host.endswith("weebcentral.com") or host.endswith("lowee.us") or host.endswith("compsci88.com"):
        return SOURCES["weebcentral"]["base"] + "/"
    if host.endswith("asurascans.com") or host.endswith("asuracomic.net"):
        return SOURCES["asura"]["base"] + "/"
    for domain, source in _REFERERS.items():
        if host == domain or host.endswith("." + domain):
            return SOURCES[source]["base"] + "/"
    return ""


_REFERERS = {"atsu.moe": "atsu", "kingofshojo.com": "kingofshojo", "mghcdn.com": "mangahub", "mangahub.io": "mangahub",
             "roliascan.com": "roliascan", "roliascan.org": "roliascan", "mangataro.yachts": "roliascan", "cocomic.co": "cocomic"}


def _fetch(url: str, params: dict[str, Any] | None = None, source: str = "weebcentral",
           timeout: float = 30) -> tuple[str, str]:
    """(page text, final address after redirects)."""
    headers = {"User-Agent": UA, "Referer": SOURCES.get(source, {}).get("base", "https://weebcentral.com") + "/"}
    if source == "mangahere" and "/chapterfun.ashx" in url:
        headers["X-Requested-With"] = "XMLHttpRequest"
    try:
        r = requests.get(url, params=params, headers=headers, timeout=timeout,
                         cookies=_ADULT_COOKIES.get(source) if MATURE else None)
        r.raise_for_status()
        return r.text, str(r.url or url)
    except requests.RequestException as e:
        raise SourceError(f"{SOURCE_NAMES.get(source, 'manga source')}: {str(e)[:120]}") from None


def _get(url: str, params: dict[str, Any] | None = None, source: str = "weebcentral", timeout: float = 30) -> str:
    return _fetch(url, params, source, timeout)[0]


def _soup(url: str, params: dict[str, Any] | None = None, source: str = "weebcentral",
          timeout: float = 30) -> BeautifulSoup:
    return BeautifulSoup(_get(url, params, source, timeout), "html.parser")


SEARCH_TIMEOUT = 8.0   # one slow site must not hold the whole search


def _abs(href: str, source: str = "weebcentral") -> str:
    base = SOURCES.get(source, SOURCES["weebcentral"])["base"]
    return urllib.parse.urljoin(base + "/", str(href or ""))


def _chapter_no(text: str) -> str:
    nums = re.findall(r"\d+(?:\.\d+)?", str(text or ""))
    return nums[-1] if nums else ""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _title_of(soup: Any, h: Any, fallback: str) -> str:  # noqa: ANN401
    """The series' real name. 2026-12-07 (owner: a series called "Mature content warning", Haganai on MangaPill): the
    adult-warning box comes first on the page, so the first <h1> was its heading. Take the first heading that is not
    site furniture, then og:title, then <title> without the site name."""
    for node in ([h] if h is not None else []) + list(soup.find_all(["h1", "h2"])):
        t = _clean(node.get_text(" ", strip=True)) if node is not None else ""
        if t and not junk_title(t):
            return t
    og = soup.find("meta", attrs={"property": "og:title"})
    for t in (str(og.get("content") or "") if og else "", soup.title.get_text(" ", strip=True) if soup.title else ""):
        t = _clean(re.split(r"\s+[-|–]\s+(?:Read|MangaPill|MangaKatana|MangaTown|MangaHere|Weeb ?Central)", t, flags=re.I)[0])
        if t and not junk_title(t):
            return t
    return fallback


def _row(source: str, sid: str, title: str, url: str, cover: str = "", synopsis: str = "") -> dict[str, Any]:
    return {"id": make_id(source, sid), "source": source, "source_name": SOURCE_NAMES[source],
            "title": _clean(title)[:160], "cover": _https(cover)[:500], "year": "", "status": "",
            "chapters": "", "synopsis": clean_desc(synopsis)[:400], "url": url}


def _detail(source: str, sid: str, row: dict[str, Any], *, author: str = "", tags: list[str] | None = None,
            language: str = "en") -> dict[str, Any]:
    if junk_title(row.get("title") or ""):
        # the site showed an adult-warning / "removed" page instead of the series
        raise SourceError(f"{SOURCE_NAMES[source]} no longer shows this series")
    if row.get("cover"):
        _COVERS[str(row.get("id") or "")] = str(row["cover"])
    return {**row, "alt": [], "tags": [t for t in (tags or []) if t][:12], "author": _clean(author)[:160],
            "rating": 0.0, "follows": 0, "total_chapters": row.get("chapters", ""),
            "languages": [language], "language": language}


def _chapter(source: str, cid: str, number: str, title: str, url: str) -> dict[str, Any]:
    return {"id": make_id(source, cid), "source": source, "source_name": SOURCE_NAMES[source],
            "chapter": _chapter_no(number), "title": _clean(title)[:120], "lang": "en",
            "date": "", "pages": 0, "url": url}


def _urls_from(html: str, source: str) -> list[str]:
    """Page URLs from either plain HTML or the packed JS used by MangaHere's chapterfun."""
    found: list[str] = []
    for value in re.findall(r"['\"]((?:https?:)?//[^'\"]+)['\"]", html):
        value = str(value).replace("\\/", "/")
        if value.startswith("//"):
            value = "https:" + value
        if not value.lower().startswith("https://"):
            continue
        host = (urllib.parse.urlsplit(value).hostname or "").lower()
        if not image_host_ok(host):
            continue
        if value not in found:
            found.append(value)
    return found


# --------------------------------------------------------------------------- Weeb Central

def _weeb_search(query: str, limit: int) -> list[dict[str, Any]]:
    params = {"text": query, "sort": "Best Match", "order": "Descending", "official": "Any",
              "anime": "Any", "adult": "Any", "display_mode": "Full Display"}
    soup = _soup("https://weebcentral.com/search/data", params, "weebcentral", SEARCH_TIMEOUT)
    out: list[dict[str, Any]] = []
    for tip in soup.select("span.tooltip.tooltip-bottom"):
        a = tip.find("a")
        href = str(a.get("href") or "") if a is not None else ""
        m = re.search(r"/series/([0-9A-Z]+)", href)
        title = _clean(tip.get("data-tip"))
        if not m or junk_title(title):
            continue
        cover = f"https://temp.compsci88.com/cover/fallback/{m.group(1)}.jpg"
        out.append(_row("weebcentral", m.group(1), title, _abs(href, "weebcentral"), cover))
        if len(out) >= limit:
            break
    return out


def _weeb_meta(soup: BeautifulSoup) -> tuple[str, str, str, str]:
    cover = ""
    img = soup.find("img", alt=re.compile(r"cover", re.I))
    if img and img.get("src"):
        cover = _abs(str(img["src"]), "weebcentral")
    author, tags, description = "", "", ""
    for ul in soup.select("ul.flex.flex-col.gap-4"):
        text = ul.get_text(" ", strip=True)
        if "Author" in text and not author:
            m = re.search(r"Author(?:\(s\))?:\s*(.*?)\s*(?:Tags(?:\(s\))?|Type|Status|Released):", text)
            author = (m.group(1) if m else "")[:160]
        if "Tag" in text and not tags:
            m = re.search(r"Tags?(?:\(s\))?:\s*(.*?)\s*(?:Type|Status|Released):", text)
            tags = (m.group(1) if m else "")[:200]
        if not description:
            p = ul.find("p")
            if p is not None:
                description = p.get_text(" ", strip=True)[:300]
    return cover, author, tags, description


def _weeb_detail(sid: str) -> dict[str, Any]:
    url = f"https://weebcentral.com/series/{sid}"
    soup = _soup(url, source="weebcentral")
    cover, author, tags, description = _weeb_meta(soup)
    h = soup.find(["h1", "h2"])
    row = _row("weebcentral", sid, _title_of(soup, h, sid), url, cover, description)
    return _detail("weebcentral", sid, row, author=author, tags=[x.strip() for x in tags.split(",")])


def _weeb_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    soup = _soup(f"https://weebcentral.com/series/{sid}/full-chapter-list", source="weebcentral")
    labels = list(reversed(soup.select("span.grow.flex.items-center.gap-2")))
    holders = list(reversed(soup.select("div.flex.items-center")))
    out: list[dict[str, Any]] = []
    for label, holder in zip(labels, holders):
        a = holder.find("a")
        href = str(a.get("href") or "") if a is not None else ""
        m = re.search(r"/chapters/([0-9A-Z]+)", href)
        text = _clean(label.get_text(" ", strip=True))
        if not m or not text:
            continue
        out.append(_chapter("weebcentral", m.group(1), text, text.split("Last Read")[0], _abs(href, "weebcentral")))
    return out[max(0, offset):][:limit or None]


def _weeb_pages(cid: str) -> list[str]:
    soup = _soup(f"https://weebcentral.com/chapters/{cid}/images",
                 {"is_prev": "False", "reading_style": "long_strip"}, "weebcentral")
    urls: list[str] = []
    for img in soup.find_all("img"):
        value = str(img.get("src") or img.get("data-src") or "")
        if not value:
            continue
        url = _abs(value, "weebcentral")
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if url.startswith("https://") and image_host_ok(host) and url not in urls:
            urls.append(url)
    if not urls:
        raise SourceError("that chapter has no pages on Weeb Central")
    return urls


# --------------------------------------------------------------------------- MangaKatana

_KATANA_RE = re.compile(r"/manga/([^/]+)/c(\d+(?:\.\d+)?)")


def _katana_search(query: str, limit: int) -> list[dict[str, Any]]:
    html, final = _fetch("https://mangakatana.com/", {"search": query, "search_by": "book_name"}, "mangakatana",
                         SEARCH_TIMEOUT)
    soup = BeautifulSoup(html, "html.parser")
    m = re.search(r"/manga/([^/?#]+)", urllib.parse.urlsplit(final).path)
    if m:
        # One exact hit: the site jumped straight to that series' page.
        h = soup.select_one("h1.heading") or soup.find("h1")
        img = soup.select_one(".cover img")
        summary = soup.select_one(".summary p") or soup.select_one(".summary")
        title = h.get_text(" ", strip=True) if h is not None else ""
        if junk_title(title):
            return []
        row = _row("mangakatana", m.group(1), title, _abs(f"/manga/{m.group(1)}", "mangakatana"),
                   str(img.get("src") or "") if img is not None else "",
                   summary.get_text(" ", strip=True) if summary is not None else "")
        row["site_exact"] = True     # the site itself says this is the series (an alt name matched)
        return [row]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in soup.select("#book_list .item"):
        a = item.select_one("h3.title a")
        if a is None:
            continue
        title = _clean(a.get_text(" ", strip=True))
        m = re.search(r"/manga/([^/?#]+)", str(a.get("href") or ""))
        if not m or junk_title(title) or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        img = item.select_one(".wrap_img img")
        out.append(_row("mangakatana", m.group(1), title, _abs(f"/manga/{m.group(1)}", "mangakatana"),
                        str(img.get("src") or "") if img is not None else ""))
        if len(out) >= limit:
            break
    return out


def _katana_detail(sid: str) -> dict[str, Any]:
    url = f"https://mangakatana.com/manga/{sid}"
    soup = _soup(url, source="mangakatana")
    h = soup.find("h1")
    cover = ""
    img = soup.find("img", alt=re.compile(r"cover", re.I))
    if img and img.get("src"):
        cover = _abs(str(img["src"]), "mangakatana")
    info = _clean((soup.select_one(".info") or soup.new_tag("i")).get_text(" ", strip=True))
    summary = _clean((soup.select_one(".summary p") or soup.select_one(".summary") or soup.new_tag("i"))
                     .get_text(" ", strip=True))
    summary = re.sub(r"^Description\s*", "", summary)
    if h is None:
        h = soup.select_one("h1.heading")
    img = img or soup.select_one(".cover img")
    if img is not None and img.get("src") and not cover:
        cover = _abs(str(img["src"]), "mangakatana")
    row = _row("mangakatana", sid, _title_of(soup, h, sid), url, cover, summary)
    m = re.search(r"Author\(s\)\s*:\s*(.*?)\s*(?:Alt name|Tags|Status|Released|Description):", info, re.I)
    return _detail("mangakatana", sid, row, author=m.group(1) if m else "")


def _katana_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    soup = _soup(f"https://mangakatana.com/manga/{sid}", source="mangakatana")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    links = list(reversed(soup.select('a[href*="/c"]')))
    for a in links:
        href = str(a.get("href") or "")
        m = _KATANA_RE.search(href)
        if not m or not m.group(1).replace(".", "") == sid.replace(".", "") or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        out.append(_chapter("mangakatana", f"{sid}:{m.group(2)}", m.group(2),
                            a.get_text(" ", strip=True), _abs(href, "mangakatana")))
    return out[max(0, offset):][:limit or None]


def _katana_pages(cid: str) -> list[str]:
    series, number = cid.rsplit(":", 1)
    url = f"https://mangakatana.com/manga/{series}/c{number}"
    html = _get(url, source="mangakatana")
    m = re.search(r"var\s+thzq\s*=\s*\[(.*?)\]", html, re.S)
    if not m:
        raise SourceError("MangaKatana: that chapter has no pages")
    urls = [x for x in re.findall(r"['\"](https?://[^'\"]+)['\"]", m.group(1))]
    if not urls:
        raise SourceError("MangaKatana: that chapter has no pages")
    return urls


# --------------------------------------------------------------------------- MangaPill

_PILL_CH = re.compile(r"/chapters/([0-9A-Za-z-]+)/")


def _pill_search(query: str, limit: int) -> list[dict[str, Any]]:
    soup = _soup("https://mangapill.com/search", {"q": query, "type": "", "status": ""}, "mangapill", SEARCH_TIMEOUT)
    covers: dict[str, str] = {}
    for a in soup.select('a[href^="/manga/"]'):
        m = re.match(r"/manga/([^/?#]+)", str(a.get("href") or ""))
        img = a.find("img")
        if m and img is not None and m.group(1) not in covers:
            covers[m.group(1)] = str(img.get("data-src") or img.get("src") or "")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in soup.select('a[href^="/manga/"]'):
        name = a.select_one("div.font-black") or a.select_one("div")
        if name is None or a.find("img") is not None:
            continue
        title = _clean(name.get_text(" ", strip=True))
        m = re.match(r"/manga/([^/?#]+)", str(a.get("href") or ""))
        if not m or junk_title(title) or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        out.append(_row("mangapill", m.group(1), title, _abs(f"/manga/{m.group(1)}", "mangapill"),
                        covers.get(m.group(1), "")))
        if len(out) >= limit:
            break
    return out


def _pill_detail(sid: str) -> dict[str, Any]:
    url = f"https://mangapill.com/manga/{sid}"
    soup = _soup(url, source="mangapill")
    h = soup.find(["h1", "h2"])
    cover = ""
    img = soup.find("img", alt=re.compile("cover", re.I)) or soup.find("img", attrs={"data-src": re.compile(r"/i/\d+")})
    if img and (img.get("src") or img.get("data-src")):
        cover = _abs(str(img.get("data-src") or img.get("src")), "mangapill")
    desc = ""
    for node in soup.select("p"):
        text = clean_desc(node.get_text(" ", strip=True))
        if len(text) > 40:
            desc = text
            break
    row = _row("mangapill", sid, _title_of(soup, h, sid), url, cover, desc)
    return _detail("mangapill", sid, row)


def _pill_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    soup = _soup(f"https://mangapill.com/manga/{sid}", source="mangapill")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in list(reversed(soup.select('a[href^="/chapters/"]'))):
        href = str(a.get("href") or "")
        m = _PILL_CH.search(href)
        title = _clean(a.get_text(" ", strip=True))
        if not m or not title or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        number = _chapter_no(title) or _chapter_no(m.group(1).rsplit("-", 1)[-1])
        out.append(_chapter("mangapill", m.group(1), number, title, _abs(href, "mangapill")))
    return out[max(0, offset):][:limit or None]


def _pill_pages(cid: str) -> list[str]:
    soup = _soup(f"https://mangapill.com/chapters/{cid}/chapter", source="mangapill")
    urls: list[str] = []
    for img in soup.find_all("img"):
        value = str(img.get("data-src") or img.get("src") or "")
        if not value:
            continue
        url = _abs(value, "mangapill")
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if url.startswith("https://") and image_host_ok(host) and url not in urls:
            urls.append(url)
    if not urls:
        raise SourceError("MangaPill: that chapter has no pages")
    return urls


# --------------------------------------------------------------------------- MangaTown

_TOWN_CH = re.compile(r"/manga/([^/]+)/c(\d+)")


def _town_search(query: str, limit: int) -> list[dict[str, Any]]:
    soup = _soup("https://www.mangatown.com/search", {"name": query}, "mangatown", SEARCH_TIMEOUT)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for li in soup.select("ul.manga_pic_list li"):
        a = li.select_one("a.manga_cover") or li.select_one('a[href^="/manga/"]')
        if a is None:
            continue
        title = _clean(a.get("title") or a.get_text(" ", strip=True))
        m = re.match(r"/manga/([^/?#]+)/", str(a.get("href") or ""))
        if not m or junk_title(title) or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        img = li.find("img")
        out.append(_row("mangatown", m.group(1), title, _abs(f"/manga/{m.group(1)}/", "mangatown"),
                        str(img.get("src") or "") if img is not None else ""))
        if len(out) >= limit:
            break
    return out


def _town_detail(sid: str) -> dict[str, Any]:
    url = f"https://www.mangatown.com/manga/{sid}/"
    soup = _soup(url, source="mangatown")
    h = soup.find("h1")
    if h is None:
        # MangaTown answers a removed series (it dropped every manhwa) with its search page, not a 404.
        raise SourceError("MangaTown no longer has this series")
    cover = ""
    img = (soup.select_one(".detail_info img") or soup.find("img", alt=re.compile("cover", re.I))
           or soup.find("img", src=re.compile("fmcdn", re.I)))
    if img and img.get("src"):
        cover = _abs(str(img["src"]), "mangatown")
    show = soup.select_one("#show")
    desc = clean_desc(show.get_text(" ", strip=True)) if show is not None else ""
    row = _row("mangatown", sid, _title_of(soup, h, sid), url, cover, desc)
    return _detail("mangatown", sid, row)


def _town_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    soup = _soup(f"https://www.mangatown.com/manga/{sid}/", source="mangatown")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in list(reversed(soup.select('a[href*="/c"]'))):
        m = _TOWN_CH.search(str(a.get("href") or ""))
        if not m or m.group(1) != sid or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        number = str(int(m.group(2)))
        out.append(_chapter("mangatown", f"{sid}:{number}", number,
                            a.get_text(" ", strip=True), _abs(f"/manga/{sid}/c{m.group(2)}/", "mangatown")))
    return out[max(0, offset):][:limit or None]


def _town_pages(cid: str) -> list[str]:
    sid, sid_no = cid.rsplit(":", 1)
    first = _soup(f"https://www.mangatown.com/manga/{sid}/c{int(sid_no):03d}/1.html", source="mangatown")
    html = str(first)
    m = re.search(r"(?:imagecount|total_pages)\s*=\s*(\d+)", html)
    total = min(200, max(1, int(m.group(1)) if m else 1))
    urls: list[str] = []
    for page in range(1, total + 1):
        soup = first if page == 1 else _soup(
            f"https://www.mangatown.com/manga/{sid}/c{int(sid_no):03d}/{page}.html", source="mangatown")
        for img in soup.find_all("img"):
            value = str(img.get("src") or img.get("data-src") or "")
            if not value or ("zjcdn" not in value and "mangatown" not in value):
                continue
            url = _abs(value, "mangatown")
            if url.lower().startswith("https://") and url not in urls:
                urls.append(url)
                break
    if not urls:
        raise SourceError("MangaTown: that chapter has no pages")
    return urls


# --------------------------------------------------------------------------- MangaHere

_HERE_CH = re.compile(r"/manga/([^/]+)/c(\d+)")


def _here_search(query: str, limit: int) -> list[dict[str, Any]]:
    soup = _soup("https://www.mangahere.cc/search", {"title": query}, "mangahere", SEARCH_TIMEOUT)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for li in soup.select("ul.manga-list-4-list li"):
        a = li.select_one("p.manga-list-4-item-title a") or li.select_one('a[href^="/manga/"]')
        if a is None:
            continue
        title = _clean(a.get("title") or a.get_text(" ", strip=True))
        m = re.match(r"/manga/([^/?#]+)/", str(a.get("href") or ""))
        if not m or junk_title(title) or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        img = li.select_one("img.manga-list-4-cover") or li.find("img")
        row = _row("mangahere", m.group(1), title, _abs(f"/manga/{m.group(1)}/", "mangahere"),
                   str(img.get("src") or "") if img is not None else "")
        latest = li.find("a", title=re.compile(r"Ch\.\s*\d"))
        if latest is not None:
            row["chapters"] = _chapter_no(latest.get_text(" ", strip=True))
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _here_detail(sid: str) -> dict[str, Any]:
    url = f"https://www.mangahere.cc/manga/{sid}/"
    soup = _soup(url, source="mangahere")
    h = soup.find("h1") or soup.select_one(".detail-info-right-title-font")
    cover = ""
    img = soup.select_one("img.detail-info-cover-img")
    meta = soup.find("meta", property="og:image")
    if img is not None and img.get("src"):
        cover = _abs(str(img["src"]), "mangahere")
    elif meta and meta.get("content"):
        cover = _abs(str(meta["content"]), "mangahere")
    full = soup.select_one(".fullcontent") or soup.select_one(".detail-info-right-content")
    desc = clean_desc(full.get_text(" ", strip=True)) if full is not None else ""
    row = _row("mangahere", sid, _title_of(soup, h, sid), url, cover, desc)
    return _detail("mangahere", sid, row)


def _here_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    # MangaHere loads its chapter list with JavaScript, but every reader page carries nextchapterurl.
    # Walking that chain is reliable and read-only; stop at the last chapter or after 300 links.
    url = f"https://www.mangahere.cc/manga/{sid}/c001/1.html"
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _ in range(300):
        html = _get(url, source="mangahere")
        m = _HERE_CH.search(urllib.parse.urlsplit(url).path)
        if not m:
            break
        number = str(int(m.group(2)))
        soup = BeautifulSoup(html, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else f"Chapter {number}"
        out.append(_chapter("mangahere", f"{sid}:{number}", number, title, url))
        nxt = re.search(r'var\s+nextchapterurl\s*=\s*"([^"]+)"', html)
        if not nxt or not nxt.group(1):
            break
        url = _abs(nxt.group(1), "mangahere")
        if url in seen:
            break
        seen.add(url)
    return out[max(0, offset):][:limit or None]


def _unpack_js(code: str) -> str:
    """Dean Edwards' packer used by MangaHere's chapterfun.ashx. Unpacked on the server, no browser."""
    m = re.search(r"eval\(function\(p,a,c,k,e,d\).*?\}\((.*),(\d+),(\d+),(.*)\.split\('\|'\),0,\{\}\)\)",
                  str(code or ""), re.S)
    if not m:
        return str(code or "")
    try:
        text = bytes(m.group(1), "utf-8").decode("unicode_escape")
        words = bytes(m.group(4), "utf-8").decode("unicode_escape").strip("'").split("|")
        count = int(m.group(3))

        def base36(n: int) -> str:
            s = ""
            while True:
                d = n % 36
                s = (chr(d + 55) if d > 9 else str(d)) + s
                n //= 36
                if not n:
                    return s.lower()

        while count:
            count -= 1
            if count < len(words) and words[count]:
                text = re.sub(r"\b" + base36(count) + r"\b", re.escape(words[count]), text)
                text = text.replace("\\'", "'")
        return text
    except (ValueError, UnicodeDecodeError, re.error):
        return str(code or "")


def _here_pages(cid: str) -> list[str]:
    sid, sid_no = cid.rsplit(":", 1)
    number = f"{int(sid_no):03d}"
    first_url = f"https://www.mangahere.cc/manga/{sid}/c{number}/1.html"
    html = _get(first_url, source="mangahere")
    comic = re.search(r"var\s+comicid\s*=\s*(\d+)", html)
    chapter = re.search(r"var\s+chapterid\s*=\s*(\d+)", html)
    total = re.search(r"var\s+imagecount\s*=\s*(\d+)", html)
    if not comic or not chapter:
        raise SourceError("MangaHere: that chapter is not available")
    params = {"cid": chapter.group(1), "language": "1", "gtk": "6", "_cid": chapter.group(1),
              "_mid": comic.group(1), "key": ""}
    urls: list[str] = []
    for page in range(1, min(200, int(total.group(1)) if total else 1) + 1):
        params["page"] = page
        packed = _get("https://www.mangahere.cc/chapterfun.ashx", params, "mangahere")
        text = _unpack_js(packed)
        bases = re.findall(r"['\"]((?:https?:)?//[^'\"]+)['\"]", text)
        base = next((x for x in bases if "compressed" in x), bases[0] if bases else "")
        paths = re.findall(r"['\"](/[^'\"]+\.(?:jpg|jpeg|png|webp))['\"]", text, re.I)
        if base and paths:
            if base.startswith("//"):
                base = "https:" + base
            for path in paths:
                url = base.rstrip("/") + path
                if url not in urls:
                    urls.append(url)
        else:
            for url in _urls_from(text, "mangahere"):
                if url not in urls:
                    urls.append(url)
    if not urls:
        raise SourceError("MangaHere: that chapter has no pages")
    return urls


# --------------------------------------------------------------------------- Asura Scans (public JSON API)
#
# The site HTML is Cloudflare-protected and its public_url token can rotate, so the adapter uses only
# api.asurascans.com. Chapter ids are "slug:number" because the page API takes the chapter number.


def _asura_json(url: str, params: dict[str, Any] | None = None, timeout: float = 30) -> dict[str, Any]:
    text = _get(url, params, "asura", timeout)
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        raise SourceError("Asura Scans: the catalog returned an unreadable reply") from None
    if not isinstance(data, dict):
        raise SourceError("Asura Scans: the catalog returned an unexpected reply")
    return data


def _asura_rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("items", "series", "data"):
            value = data.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def _asura_search(query: str, limit: int) -> list[dict[str, Any]]:
    data = _asura_json("https://api.asurascans.com/api/series", {"search": query, "page": 1}, SEARCH_TIMEOUT).get("data")
    out: list[dict[str, Any]] = []
    for item in _asura_rows(data):
        slug = _clean(item.get("slug") or item.get("id") or "")
        title = _clean(item.get("title") or "")
        if not slug or not title:
            continue
        synopsis = BeautifulSoup(str(item.get("description") or ""), "html.parser").get_text(" ", strip=True)
        url = _abs(str(item.get("public_url") or f"/comics/{slug}"), "asura")
        row = _row("asura", slug, title, url, str(item.get("cover") or item.get("cover_url") or ""), synopsis)
        row["chapters"] = str(item.get("chapter_count") or "")
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _asura_detail(sid: str) -> dict[str, Any]:
    slug = urllib.parse.quote(sid, safe="")
    data = _asura_json(f"https://api.asurascans.com/api/series/{slug}").get("series") or {}
    title = _clean(data.get("title") or sid)
    synopsis = BeautifulSoup(str(data.get("description") or ""), "html.parser").get_text(" ", strip=True)
    url = _abs(str(data.get("public_url") or f"/comics/{sid}"), "asura")
    row = _row("asura", sid, title, url, str(data.get("cover") or data.get("cover_url") or ""), synopsis)
    row["chapters"] = str(data.get("chapter_count") or "")
    tags = data.get("genres") or []
    return _detail("asura", sid, row, tags=[str(x) for x in tags], language="en")


def _asura_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    slug = urllib.parse.quote(sid, safe="")
    rows = _asura_rows(_asura_json(f"https://api.asurascans.com/api/series/{slug}/chapters",
                                   {"page": 1}).get("data"))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in reversed(rows):                 # the API returns newest first; the shelf wants oldest first
        number = str(item.get("number") or "").strip()
        if not number or number in seen:
            continue
        if item.get("is_premium") or item.get("access_gate"):
            continue
        seen.add(number)
        out.append(_chapter("asura", f"{sid}:{number}", number,
                            str(item.get("title") or f"Chapter {number}"),
                            f"https://asurascans.com/comics/{sid}/chapter/{number}"))
    return out[max(0, offset):][:limit or None]


def _asura_pages(cid: str) -> list[str]:
    try:
        sid, number = cid.rsplit(":", 1)
    except ValueError:
        raise SourceError("Asura Scans: bad chapter id") from None
    if not sid or not number:
        raise SourceError("Asura Scans: bad chapter id")
    slug = urllib.parse.quote(sid, safe="")
    data = _asura_json(f"https://api.asurascans.com/api/series/{slug}/chapters/"
                       f"{urllib.parse.quote(number, safe='')}")
    if data.get("access_gate"):
        raise SourceError("Asura Scans: that chapter is locked")
    chapter = (data.get("data") or {}).get("chapter") or {}
    urls: list[str] = []
    for item in chapter.get("pages") or []:
        url = str((item or {}).get("url") or "") if isinstance(item, dict) else str(item or "")
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if url.startswith("https://") and image_host_ok(host) and url not in urls:
            urls.append(url)
    if not urls:
        raise SourceError("Asura Scans: that chapter has no pages")
    return urls


# --------------------------------------------------------------------------- 2026-12-20: shared helpers

def _json(source: str, url: str, params: dict[str, Any] | None = None, timeout: float = 30, *,
          body: Any = None, form: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    """A site's JSON answer; with `body` (JSON) or `form` it is sent as a POST."""
    headers = {"User-Agent": UA, "Referer": SOURCES[source]["base"] + "/", "Accept": "application/json"}
    try:
        if body is None and form is None:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
        else:
            r = requests.post(url, params=params, json=body, data=form, headers=headers, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError) as e:
        raise SourceError(f"{SOURCE_NAMES[source]}: {str(e)[:120]}") from None


def _page_list(source: str, found: list[Any]) -> list[str]:
    """Page addresses in reading order. One page on an unknown server fails the chapter: leaving it out would save a
    chapter with a hole in it."""
    urls: list[str] = []
    for value in found:
        url = _https(str(value or "").strip())
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if not url.startswith("https://") or not image_host_ok(host):
            raise SourceError(f"{SOURCE_NAMES[source]}: a page is on an unknown image server ({host or 'none'})")
        if url not in urls:
            urls.append(url)
    if not urls:
        raise SourceError(f"{SOURCE_NAMES[source]}: that chapter has no pages")
    return urls


def _num_text(value: Any) -> str:  # noqa: ANN401
    """12 -> "12", 12.0 -> "12", "131-5" -> "131.5"."""
    text = str(value if value is not None else "").strip()
    m = re.fullmatch(r"(\d+)[.-](\d+)", text)
    if m:
        frac = m.group(2).rstrip("0")
        return f"{int(m.group(1))}.{frac}" if frac else str(int(m.group(1)))
    return str(int(text)) if text.isdigit() else text


def _mark_exact(row: dict[str, Any], query: str, names: list[Any]) -> dict[str, Any]:
    """The query is another name of this series: search_all must not drop it for its different main title."""
    q = norm_title(query)
    if q and any(norm_title(n) == q for n in names):
        row["site_exact"] = True
    return row


# --------------------------------------------------------------------------- Atsu (JSON)

def _atsu_cover(value: Any) -> str:  # noqa: ANN401
    path = str((value or {}).get("image") if isinstance(value, dict) else value or "").lstrip("/")
    if not path or path == "None":
        return ""
    return "https://cdn.atsu.moe/" + (path if path.startswith("static/") else "static/" + path)


def _atsu_search(query: str, limit: int) -> list[dict[str, Any]]:
    data = _json("atsu", "https://atsu.moe/collections/manga/documents/search",
                 {"q": query, "query_by": "title,englishTitle,otherNames", "per_page": max(1, min(limit, 40))},
                 SEARCH_TIMEOUT)
    out: list[dict[str, Any]] = []
    for hit in data.get("hits") or []:
        d = hit.get("document") or {}
        sid, title = str(d.get("id") or ""), _clean(d.get("englishTitle") or d.get("title") or "")
        if (not sid or junk_title(title) or d.get("hidden") or (d.get("medium") or "Comic") != "Comic"
                or (d.get("isAdult") and not MATURE)):
            continue
        row = _row("atsu", sid, title, f"https://atsu.moe/manga/{sid}", _atsu_cover(d.get("poster")),
                   str(d.get("synopsis") or ""))
        row["chapters"] = str(d.get("chapterCount") or "")
        row["status"] = str(d.get("status") or "").lower()
        out.append(_mark_exact(row, query, [d.get("title"), *(d.get("otherNames") or [])]))
    return out[:limit]


def _atsu_detail(sid: str) -> dict[str, Any]:
    d = _json("atsu", "https://atsu.moe/api/manga/page", {"id": sid}).get("mangaPage") or {}
    row = _row("atsu", sid, d.get("englishTitle") or d.get("title") or "", f"https://atsu.moe/manga/{sid}",
               _atsu_cover(d.get("poster")), str(d.get("synopsis") or ""))
    row["chapters"] = str(d.get("distinctChapterCount") or "")
    row["status"] = str(d.get("status") or "").lower()
    authors = list(dict.fromkeys(str(a.get("name") or "") for a in d.get("authors") or []))
    genres = [str(g.get("name") or "") for g in d.get("genres") or [] if g.get("name")]
    out = _detail("atsu", sid, row, author=", ".join(a for a in authors if a), tags=genres)
    out["genres"] = genres
    out["themes"] = [str(g["name"]) for g in d.get("tags") or [] if g.get("name") and not g.get("isSpoiler")]   # some tags give the story away
    out["type"] = str(d.get("type") or "")
    out["names"] = [str(n) for n in d.get("otherNames") or [] if n][:20]
    try:
        out["year"] = str(time.gmtime(float(d["released"]) / 1000).tm_year) if d.get("released") else ""
        out["rating"] = float(d.get("avgRating") or 0)
        out["read_min"] = int(float((d.get("readTime") or {}).get("average") or 0) / 60)   # the whole series, from their readers
    except (TypeError, ValueError, OverflowError, OSError, AttributeError):
        pass
    return out


def _atsu_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    """Several groups can have the same chapter: the group with the most chapters is used, the others fill its holes."""
    rows = [c for c in _json("atsu", "https://atsu.moe/api/manga/allChapters", {"mangaId": sid}).get("chapters") or []
            if c.get("id") and c.get("number") is not None]
    size: dict[str, int] = {}
    for c in rows:
        group = str(c.get("scanlationMangaId") or "")
        size[group] = size.get(group, 0) + 1
    rows.sort(key=lambda c: (float(c["number"]), -size[str(c.get("scanlationMangaId") or "")]))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in rows:
        number = _num_text(c["number"])
        if number in seen:
            continue
        seen.add(number)
        out.append(_chapter("atsu", f"{sid}:{c['id']}", number, str(c.get("title") or f"Chapter {number}"),
                            f"https://atsu.moe/read/{sid}/{c['id']}"))
    return out[max(0, offset):][:limit or None]


def _atsu_pages(cid: str) -> list[str]:
    sid, chapter = cid.split(":", 1)
    data = _json("atsu", "https://atsu.moe/api/read/chapter", {"mangaId": sid, "chapterId": chapter})
    pages = (data.get("readChapter") or {}).get("pages") or []
    pages.sort(key=lambda p: int(p.get("number") or 0))
    return _page_list("atsu", [urllib.parse.urljoin("https://cdn.atsu.moe/", str(p.get("image") or "")) for p in pages])


# --------------------------------------------------------------------------- King of Shojo

def _king_img(url: Any) -> str:  # noqa: ANN401
    """Many pictures are linked through WordPress' picture proxy (i0.wp.com/<real address>): use the real address."""
    return re.sub(r"^https?://i\d\.wp\.com/", "https://", str(url or "").strip())


def _king_search(query: str, limit: int) -> list[dict[str, Any]]:
    soup = _soup("https://kingofshojo.com/", {"s": query}, "kingofshojo", SEARCH_TIMEOUT)
    out: list[dict[str, Any]] = []
    for a in soup.select(".bsx > a"):
        m = re.search(r"/manga/([^/?#]+)", str(a.get("href") or ""))
        title = _clean(a.get("title") or a.get_text(" ", strip=True))
        if not m or junk_title(title) or a.select_one(".novelabel") is not None:
            continue
        img, latest = a.find("img"), a.select_one(".epxs")
        row = _row("kingofshojo", m.group(1), title, str(a["href"]), _king_img(img.get("src")) if img is not None else "")
        row["chapters"] = _chapter_no(latest.get_text(" ", strip=True)) if latest is not None else ""
        out.append(row)
    return out[:limit]


def _king_detail(sid: str) -> dict[str, Any]:
    url = f"https://kingofshojo.com/manga/{sid}/"
    soup = _soup(url, source="kingofshojo")
    img, desc = soup.select_one(".thumb img"), soup.select_one('.entry-content[itemprop="description"]')
    row = _row("kingofshojo", sid, _title_of(soup, soup.select_one("h1.entry-title"), sid), url,
               _king_img(img.get("src")) if img is not None else "",
               desc.get_text(" ", strip=True) if desc is not None else "")
    return _detail("kingofshojo", sid, row, tags=[a.get_text(strip=True) for a in soup.select(".mgen a")])


def _king_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    soup = _soup(f"https://kingofshojo.com/manga/{sid}/", source="kingofshojo")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for li in reversed(soup.select("#chapterlist li[data-num]")):
        a = li.select_one(".eph-num a")
        path = urllib.parse.urlsplit(str(a.get("href") or "")).path.strip("/") if a is not None else ""
        number = _chapter_no(li.get("data-num"))
        if not path or "/" in path or not number or number in seen:     # a locked chapter has no address
            continue
        seen.add(number)
        label = a.select_one(".chapternum")
        out.append(_chapter("kingofshojo", path, number, label.get_text(" ", strip=True) if label is not None
                            else f"Chapter {number}", f"https://kingofshojo.com/{path}/"))
    return out[max(0, offset):][:limit or None]


def _king_pages(cid: str) -> list[str]:
    html = _get(f"https://kingofshojo.com/{urllib.parse.quote(urllib.parse.unquote(cid), safe='')}/", source="kingofshojo")
    start = html.find("ts_reader.run(")
    if start < 0:
        raise SourceError("King of Shojo: that chapter has no pages")
    data, _ = json.JSONDecoder().raw_decode(html, start + len("ts_reader.run("))
    servers = [s.get("images") or [] for s in data.get("sources") or []]
    return _page_list("kingofshojo", [_king_img(u) for u in next((s for s in servers if s), [])])


# --------------------------------------------------------------------------- MangaHub (the site's own GraphQL)

def _hub_query(query: str, timeout: float = 30) -> dict[str, Any]:
    data = _json("mangahub", "https://mangahub.io/graphql", timeout=timeout, body={"query": query})
    if not isinstance(data, dict) or data.get("errors") or not isinstance(data.get("data"), dict):
        why = str(((data.get("errors") or [{}])[0] or {}).get("message") or "") if isinstance(data, dict) else ""
        raise SourceError(f"MangaHub: {why[:100] or 'an unexpected reply'}")
    return data["data"]


def _hub_row(d: dict[str, Any]) -> dict[str, Any]:
    slug = str(d.get("slug") or "")
    row = _row("mangahub", slug, d.get("title") or "", f"https://mangahub.io/manga/{slug}",
               f"https://thumb.mghcdn.com/{d['image']}" if d.get("image") else "", str(d.get("description") or ""))
    row["chapters"], row["status"] = _num_text(d.get("latestChapter") or ""), str(d.get("status") or "").lower()
    return row


def _hub_search(query: str, limit: int) -> list[dict[str, Any]]:
    data = _hub_query("{search(x:m01,q:%s,mod:ALPHABET,limit:%d,offset:0){rows{title,slug,status,image,latestChapter}}}"
                      % (json.dumps(query), max(1, min(limit, 30))), SEARCH_TIMEOUT)
    return [_hub_row(d) for d in (data.get("search") or {}).get("rows") or []
            if d.get("slug") and not junk_title(d.get("title") or "")][:limit]


def _hub_detail(sid: str) -> dict[str, Any]:
    d = _hub_query("{manga(x:m01,slug:%s){title,slug,status,image,latestChapter,author,genres,description}}"
                   % json.dumps(sid)).get("manga")
    if not d:
        raise SourceError("MangaHub no longer has this series")
    return _detail("mangahub", sid, _hub_row({**d, "slug": sid}), author=str(d.get("author") or ""),
                   tags=[x.strip() for x in str(d.get("genres") or "").split(",")])


def _hub_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    d = _hub_query("{manga(x:m01,slug:%s){chapters{number,title}}}" % json.dumps(sid)).get("manga") or {}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in sorted((c for c in d.get("chapters") or [] if c.get("number") is not None), key=lambda c: float(c["number"])):
        number = _num_text(c["number"])
        if number in seen:
            continue
        seen.add(number)
        out.append(_chapter("mangahub", f"{sid}:{number}", number, str(c.get("title") or f"Chapter {number}"),
                            f"https://mangahub.io/chapter/{sid}/chapter-{number}"))
    return out[max(0, offset):][:limit or None]


def _hub_pages(cid: str) -> list[str]:
    sid, number = cid.rsplit(":", 1)
    d = _hub_query("{chapter(x:m01,slug:%s,number:%s){pages}}" % (json.dumps(sid), float(number))).get("chapter") or {}
    pages = json.loads(d.get("pages") or "{}")
    return _page_list("mangahub", [f"https://imgx.mghcdn.com/{pages.get('p') or ''}{name}" for name in pages.get("i") or []])


# --------------------------------------------------------------------------- Roliascan (JSON; ids are "number-slug": a "/" would break /v1/manga/{id})

def _rolia_search(query: str, limit: int) -> list[dict[str, Any]]:
    data = _json("roliascan", "https://roliascan.com/auth/search", timeout=SEARCH_TIMEOUT,
                 body={"query": query, "limit": max(1, min(limit, 20))})
    out: list[dict[str, Any]] = []
    for d in data.get("results") or []:
        slug, title = str(d.get("slug") or ""), _clean(BeautifulSoup(str(d.get("title") or ""), "html.parser").get_text())
        if not d.get("id") or not slug or junk_title(title) or "novel" in str(d.get("type") or "").lower():
            continue
        row = _row("roliascan", f"{d['id']}-{slug}", title, f"https://roliascan.com/manga/{slug}/",
                   str(d.get("thumbnail") or ""), str(d.get("description") or ""))
        row["status"] = str(d.get("status") or "").lower()
        out.append(_mark_exact(row, query, [n for a in d.get("alt_titles") or [] for n in str(a).split("|")]))
    return out[:limit]


def _rolia_detail(sid: str) -> dict[str, Any]:
    url = f"https://roliascan.com/manga/{sid.split('-', 1)[1]}/"
    soup = _soup(url, source="roliascan")
    named = soup.select_one("[data-manga-title]")
    title = str(named["data-manga-title"]) if named is not None else _title_of(soup, None, "")
    cover, desc = soup.find("meta", property="og:image"), soup.find("meta", attrs={"name": "description"})
    return _detail("roliascan", sid, _row("roliascan", sid, title, url, str(cover.get("content") or "") if cover else "",
                                          str(desc.get("content") or "") if desc else ""))


def _rolia_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    manga_id, rows = sid.split("-", 1)[0], []
    for start in range(0, 5000, 500):
        data = _json("roliascan", "https://roliascan.com/auth/manga-chapters",
                     {"manga_id": manga_id, "offset": start, "limit": 500, "order": "ASC"})
        part = data.get("chapters") or []
        rows += part
        if len(part) < 500:
            break
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in rows:
        number = _num_text(c.get("chapter"))
        if (not c.get("id") or not number or number in seen or str(c.get("language") or "en").lower() != "en"
                or str(c.get("chapter_type") or "media") != "media"):
            continue
        seen.add(number)
        title = _clean(c.get("title"))
        out.append(_chapter("roliascan", str(c["id"]), number, title if title not in ("", "N/A") else f"Chapter {number}",
                            str(c.get("url") or "")))
    out.sort(key=lambda c: float(c["chapter"] or 0))
    return out[max(0, offset):][:limit or None]


def _rolia_pages(cid: str) -> list[str]:
    data = _json("roliascan", "https://roliascan.com/auth/chapter-content", {"chapter_id": cid})
    return _page_list("roliascan", data.get("images") or [])


# --------------------------------------------------------------------------- Cocomic

def _coco_search(query: str, limit: int) -> list[dict[str, Any]]:
    data = _json("cocomic", "https://cocomic.co/wp-admin/admin-ajax.php", timeout=SEARCH_TIMEOUT,
                 form={"action": "wp-manga-search-manga", "title": query})
    found = data.get("data") if isinstance(data, dict) and data.get("success") else []
    out: list[dict[str, Any]] = []
    for d in found or []:
        m = re.search(r"/manga/([^/?#]+)", str(d.get("url") or ""))
        title = _clean(BeautifulSoup(str(d.get("title") or ""), "html.parser").get_text())
        if m and not junk_title(title):
            out.append(_row("cocomic", m.group(1), title, str(d["url"])))
    return out[:limit]


def _coco_detail(sid: str) -> dict[str, Any]:
    url = f"https://cocomic.co/manga/{sid}/"
    soup = _soup(url, source="cocomic")
    og = soup.find("meta", property="og:image")
    img = soup.select_one(".summary_image img")
    cover = str((img.get("data-src") or img.get("src")) if img is not None else (og.get("content") if og else "") or "")
    desc = soup.select_one(".summary__content") or soup.select_one(".description-summary")
    row = _row("cocomic", sid, _title_of(soup, soup.select_one(".post-title h1"), sid), url, cover,
               desc.get_text(" ", strip=True) if desc is not None else "")
    return _detail("cocomic", sid, row, tags=[a.get_text(strip=True) for a in soup.select(".genres-content a")])


def _coco_chapters(sid: str, limit: int, offset: int) -> list[dict[str, Any]]:
    url = f"https://cocomic.co/manga/{sid}/ajax/chapters/"
    try:
        r = requests.post(url, headers={"User-Agent": UA, "Referer": f"https://cocomic.co/manga/{sid}/"}, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        raise SourceError(f"Cocomic: {str(e)[:120]}") from None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for li in reversed(BeautifulSoup(r.text, "html.parser").select("li.wp-manga-chapter")):
        a = li.find("a", href=re.compile(r"/manga/[^/]+/[^/]+/?$"))
        if a is None or any(c.startswith("premium") for c in li.get("class") or []):     # only the free chapters
            continue
        slug = str(a["href"]).rstrip("/").rsplit("/", 1)[-1]
        text = _clean(a.get_text(" ", strip=True))
        m = re.search(r"chapter[\s-]*(\d+(?:[.-]\d+)?)", text, re.I) or re.search(r"chapter-(\d+(?:-\d+)?)", slug)
        number = _num_text(m.group(1)) if m else ""
        if not number or number in seen:
            continue
        seen.add(number)
        out.append(_chapter("cocomic", f"{sid}:{slug}", number, text, str(a["href"])))
    return out[max(0, offset):][:limit or None]


def _coco_pages(cid: str) -> list[str]:
    sid, slug = cid.split(":", 1)
    soup = _soup(f"https://cocomic.co/manga/{sid}/{slug}/", source="cocomic")
    return _page_list("cocomic", [str(i.get("data-src") or i.get("src") or "").strip()
                                  for i in soup.select("img[data-page], img.wp-manga-chapter-img")])


# --------------------------------------------------------------------------- registry API

_SEARCH = {"weebcentral": _weeb_search, "mangakatana": _katana_search, "mangapill": _pill_search,
           "mangatown": _town_search, "mangahere": _here_search, "asura": _asura_search,
           "atsu": _atsu_search, "kingofshojo": _king_search, "mangahub": _hub_search, "roliascan": _rolia_search, "cocomic": _coco_search}
_DETAIL = {"weebcentral": _weeb_detail, "mangakatana": _katana_detail, "mangapill": _pill_detail,
           "mangatown": _town_detail, "mangahere": _here_detail, "asura": _asura_detail,
           "atsu": _atsu_detail, "kingofshojo": _king_detail, "mangahub": _hub_detail, "roliascan": _rolia_detail, "cocomic": _coco_detail}
_CHAPTERS = {"weebcentral": _weeb_chapters, "mangakatana": _katana_chapters, "mangapill": _pill_chapters,
             "mangatown": _town_chapters, "mangahere": _here_chapters, "asura": _asura_chapters,
             "atsu": _atsu_chapters, "kingofshojo": _king_chapters, "mangahub": _hub_chapters, "roliascan": _rolia_chapters, "cocomic": _coco_chapters}
_PAGES = {"weebcentral": _weeb_pages, "mangakatana": _katana_pages, "mangapill": _pill_pages,
          "mangatown": _town_pages, "mangahere": _here_pages, "asura": _asura_pages,
          "atsu": _atsu_pages, "kingofshojo": _king_pages, "mangahub": _hub_pages, "roliascan": _rolia_pages, "cocomic": _coco_pages}


_COVERS: dict[str, str] = {}        # series id -> cover address, from search/detail pages (for /v1/manga/{id}/cover)
_SEARCH_CACHE: dict[str, tuple[float, int, list[dict[str, Any]]]] = {}   # query -> (when, limit asked, rows)
_SEARCH_LOCK = threading.Lock()
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=24, thread_name_prefix="manga-src")


def cover_for(mid: str) -> str:
    return _COVERS.get(str(mid or ""), "")


def search_all(query: str, limit: int = 20, every_site: bool = False) -> list[dict[str, Any]]:
    """Every catalog at once (2026-12-06: they used to run one after another, 6-30 s per search).

    Rows are cleaned (no site links / banners), the same series from several sites is shown once (the first site in
    SOURCES order keeps it), and the best title matches come first. Results are kept 15 minutes.
    every_site: the same series is listed once per site instead (search_sites)."""
    q = _clean(query)[:100]
    if len(q) < 2:
        return []
    key = f"{q.casefold()}|{int(MATURE)}|{int(every_site)}"
    with _SEARCH_LOCK:
        hit = _SEARCH_CACHE.get(key)
        if hit and time.time() - hit[0] < 15 * 60 and hit[1] >= limit:      # a search for 1 row knows nothing about 20
            return hit[2][:max(1, limit)]
    futs = {_POOL.submit(fn, q, max(1, limit)): source for source, fn in _SEARCH.items()
            if not (every_site and source in BAD_ORDER)}   # every_site = looking for a backup: only sites that need no check
    found: dict[str, list[dict[str, Any]]] = {}
    done, _ = concurrent.futures.wait(futs, timeout=SEARCH_TIMEOUT + 4)
    for fut in done:
        try:
            found[futs[fut]] = [r for r in fut.result() if not junk_title(r.get("title") or "")
                                and (r.pop("site_exact", False) or relevance(q, str(r.get("title") or "")) >= MIN_RELEVANCE)]
        except (SourceError, OSError, ValueError, AttributeError, TypeError):
            continue    # one site's outage never hides MangaDex or the other catalogs
    rank = {s: i for i, s in enumerate(SOURCES)}
    rows = [r for s in sorted(found, key=lambda s: rank.get(s, 99)) for r in found[s]]
    rows.sort(key=lambda r: -relevance(q, str(r.get("title") or "")))   # stable: source order breaks ties
    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    unique: list[dict[str, Any]] = []
    for row in rows:
        rid, nt = str(row.get("id") or ""), norm_title(row.get("title") or "")
        if not rid or rid in seen_ids or (
                nt in seen_titles and (not every_site or row.get("source") in SLOW_LISTS)):
            continue
        seen_ids.add(rid)
        seen_titles.add(nt)
        if row.get("cover"):
            _COVERS[rid] = str(row["cover"])
        unique.append(row)
    if unique:   # an outage or an empty answer is not cached, the next search tries again
        with _SEARCH_LOCK:
            if len(_SEARCH_CACHE) > 300:
                _SEARCH_CACHE.clear()
            _SEARCH_CACHE[key] = (time.time(), limit, unique)
    return unique[:max(1, limit)]


# Listing MangaHere's chapters walks the series page by page (up to 300 requests): only when no other site has it.
SLOW_LISTS = {"mangahere"}


# 2026-12-21 (owner: "fix the duplicate showing on search"): sites name the same series differently ("Monster's Live
# Streaming", "Monster's Streamer Star", "Monster Livestream Star"), so the title check misses it. Rows whose titles share
# a real word and whose covers look the same (a small picture fingerprint) are one series: the first row stays.
_HASHES: dict[str, int | None] = {}
_HASH_LOCK = threading.Lock()
COVER_SAME = 10        # differing bits out of 64; the same artwork re-encoded by two sites is far below this
_WORD_MIN = 4


def _cover_hash(url: str) -> int | None:
    with _HASH_LOCK:
        if url in _HASHES:
            return _HASHES[url]
    h = None
    u = _https(url)
    host = (urllib.parse.urlsplit(u).hostname or "").lower()
    if u.startswith("https://") and (image_host_ok(host) or host in ("uploads.mangadex.org", "cdn.mangadex.org")):
        try:
            r = requests.get(u, headers={"User-Agent": UA, "Referer": referer_for(u)}, timeout=4)
            r.raise_for_status()
            if 512 < len(r.content) < 8 * 1024 * 1024:
                import io

                from PIL import Image
                im = Image.open(io.BytesIO(r.content)).convert("L").resize((9, 8))
                px = list(im.getdata())
                h = sum(1 << i for i in range(64) if px[(i // 8) * 9 + i % 8] > px[(i // 8) * 9 + i % 8 + 1])
        except Exception:  # noqa: BLE001 - a cover that can't be read only means no cover check for that row
            h = None
    with _HASH_LOCK:
        if len(_HASHES) > 2000:
            _HASHES.clear()
        _HASHES[url] = h
    return h


def _words(title: str) -> set[str]:
    return {w for w in norm_title(title).replace(" s ", " ").split() if len(w) >= _WORD_MIN and w not in _STOP}


def drop_same_covers(rows: list[dict[str, Any]], look: int = 16) -> list[dict[str, Any]]:
    """Leave out a row that is the same series as an earlier one (shared title word + same-looking cover)."""
    head = rows[:look]
    words = [_words(str(r.get("title") or "")) for r in head]
    pairs = [(i, j) for j in range(len(head)) for i in range(j) if words[i] & words[j]
             and head[i].get("cover") and head[j].get("cover")]
    if not pairs:
        return rows
    urls = list(dict.fromkeys(str(head[k]["cover"]) for p in pairs for k in p))
    futs = {u: _POOL.submit(_cover_hash, u) for u in urls}
    concurrent.futures.wait(futs.values(), timeout=6)
    hashes = {u: f.result() if f.done() else None for u, f in futs.items()}
    gone: set[int] = set()
    for i, j in pairs:
        if i in gone or j in gone:
            continue
        a, b = hashes.get(str(head[i]["cover"])), hashes.get(str(head[j]["cover"]))
        if a is not None and b is not None and bin(a ^ b).count("1") <= COVER_SAME:
            gone.add(j)
    return [r for k, r in enumerate(head) if k not in gone] + rows[look:]


def search_sites(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """2026-12-20: every site that has the series, for filling missing chapters. The normal search names only the first
    site per title, so a second site with the missing chapters was never found."""
    if search is not search_all:     # an offline test replaced the search
        return search(query, limit)
    return search_all(query, limit * 4, every_site=True)


search = search_all   # tests that must stay offline replace `search`; `search_all` is always the real one


def cover_bytes(mid: str) -> bytes | None:
    """The catalog's own cover for an external series (fetched with the site as Referer, allowed hosts only)."""
    url = cover_for(mid)
    if not url:
        try:
            url = str(details(mid).get("cover") or "")
        except SourceError:
            return None
    return cover_from(url, mid)


def cover_from(url: str, mid: str) -> bytes | None:
    """2026-12-18: a cover by its saved link, so it still shows while the site's own pages are down."""
    url = _https(url)
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not url.startswith("https://") or not image_host_ok(host):
        return None
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Referer": referer_for(url) or referer_for(
            SOURCES[split_id(mid)[0]]["base"]) if split_id(mid) else ""}, timeout=15)
        r.raise_for_status()
        data = r.content
        return data if 512 < len(data) < 8 * 1024 * 1024 else None
    except requests.RequestException:
        return None


def details(mid: str) -> dict[str, Any]:
    part = split_id(mid)
    if not part:
        raise SourceError("unknown manga source")
    source, sid = part
    try:
        return _DETAIL[source](sid)
    except SourceError:
        raise
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise SourceError(f"{SOURCE_NAMES[source]}: {str(e)[:120]}") from None


def chapters(mid: str, limit: int = 0, offset: int = 0) -> list[dict[str, Any]]:
    part = split_id(mid)
    if not part:
        raise SourceError("unknown manga source")
    source, sid = part
    try:
        return _CHAPTERS[source](sid, limit, offset)
    except SourceError:
        raise
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise SourceError(f"{SOURCE_NAMES[source]}: {str(e)[:120]}") from None


def shuffled_page_urls(chapter_id: str) -> list[str]:
    """The pages of a BAD_ORDER site as it sends them. Only for manga._ordered_pages, which checks the order."""
    source, cid = split_id(chapter_id) or ("", "")
    if source not in BAD_ORDER:
        raise SourceError("unknown manga source")
    try:
        return _PAGES[source](cid)
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise SourceError(f"{SOURCE_NAMES[source]}: {str(e)[:120]}") from None


def page_urls(chapter_id: str) -> list[str]:
    part = split_id(chapter_id)
    if not part:
        raise SourceError("unknown manga source")
    source, cid = part
    if source in BAD_ORDER:
        raise SourceError(f"{SOURCE_NAMES[source]}: the page order of this site has to be checked first")
    try:
        return _PAGES[source](cid)
    except SourceError:
        raise
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise SourceError(f"{SOURCE_NAMES[source]}: {str(e)[:120]}") from None
