"""Book sites the owner adds themselves (so any legal source of free books can be searched from the Books apps).

A site is {id, name, search_url, result_regex, download_regex, hosts}:
  search_url      https address with {q} where the search words go, e.g. https://example.org/search?q={q}
  result_regex    optional; matches one result in the search page with groups (link, title[, author]). Without it,
                  every link to a book file (.epub, .pdf, ...) on the page is a result.
  download_regex  optional; on a result's own page, group 1 is the book file's link. Without it the first link to a
                  book file is used.
  hosts           optional extra host names the files may come from (the search address's host is always allowed).
Only https, only those hosts (redirects included), never private addresses, size capped, and the caller virus-scans.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import shutil
import socket
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import jsonfile
import open_books as ob

PATH = Path(__file__).resolve().parent / "book_sites.json"
EXTS = ("epub", "pdf", "mobi", "azw3", "fb2", "djvu", "cbz", "txt", "docx", "rtf", "lit")
HREF = re.compile(r"""<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.S | re.I)
MAX_SITES = 20


def is_book_ext(name: Any) -> bool:
    """Whether a file name ends in a supported book extension (for a result link)."""
    return str(name or "").lower().rsplit(".", 1)[-1] in EXTS


def host_of(site: dict[str, Any]) -> str:
    """The search host of a custom site (for a settings row)."""
    return urllib.parse.urlparse(str(site.get("search_url") or "")).hostname or ""


def all_hosts(site: dict[str, Any]) -> list[str]:
    """Every host a site may fetch from: its search host first, then the extras, without repeats."""
    out: list[str] = []
    for h in [host_of(site), *(site.get("hosts") or [])]:
        h = str(h or "").strip().lower()
        if h and h not in out:
            out.append(h)
    return out


def site_line(site: dict[str, Any]) -> str:
    """One-line summary of a site for a settings list: name, host and configured regexes."""
    bits = [host_of(site)]
    if site.get("result_regex"):
        bits.append("results pattern")
    if site.get("download_regex"):
        bits.append("download pattern")
    return f"{site.get('name', '?')} ({'; '.join(bits)})" if bits else str(site.get("name", "?"))


def search_preview(site: dict[str, Any], query: str) -> str:
    """The search address for a query, with the words safely encoded (no network call)."""
    return str(site.get("search_url") or "").replace("{q}", urllib.parse.quote(str(query or "").strip()[:100]))


def load() -> list[dict[str, Any]]:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [s for s in data if isinstance(s, dict) and s.get("id") and s.get("search_url")] if isinstance(data, list) else []


def find(site_id: str) -> dict[str, Any]:
    for s in load():
        if s["id"] == site_id:
            return s
    raise ValueError("unknown site")


def _bad_host(host: str) -> bool:
    h = host.lower().rstrip(".")
    if not h or h == "localhost" or h.endswith((".local", ".internal", ".lan", ".home")) or "." not in h:
        return True
    try:
        return not ipaddress.ip_address(h).is_global
    except ValueError:
        return False


def _public(host: str) -> None:
    """The name must resolve only to public addresses (keeps the server from being pointed at the home network)."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        raise OSError(f"cannot find {host}") from None
    for i in infos:
        if not ipaddress.ip_address(i[4][0]).is_global:
            raise OSError(f"{host} points to a private address")


def validate(d: dict[str, Any]) -> dict[str, Any]:
    name = str(d.get("name", "")).strip()[:40]
    url = str(d.get("search_url", "")).strip()
    p = urllib.parse.urlparse(url)
    if not name:
        raise ValueError("give the site a name")
    if p.scheme != "https" or not p.hostname or "{q}" not in url or _bad_host(p.hostname):
        raise ValueError("the search address must be a public https address containing {q}")
    out: dict[str, Any] = {"id": re.sub(r"[^a-z0-9]+", "-", str(d.get("id") or name).lower()).strip("-")[:30] or "site",
                           "name": name, "search_url": url[:500]}
    for key in ("result_regex", "download_regex"):
        rx = str(d.get(key, "")).strip()[:400]
        if rx:
            try:
                n = re.compile(rx, re.S | re.I).groups
            except re.error as e:
                raise ValueError(f"{key} is not a valid pattern ({e})") from None
            if key == "result_regex" and n < 2:
                raise ValueError("result_regex needs two groups: (link) and (title)")
            if key == "download_regex" and n < 1:
                raise ValueError("download_regex needs one group: (file link)")
        out[key] = rx
    hosts = [str(h).strip().lower() for h in d.get("hosts") or [] if str(h).strip()]
    if any(_bad_host(h) or not re.fullmatch(r"[a-z0-9.\-]+", h) for h in hosts):
        raise ValueError("extra hosts must be public host names")
    out["hosts"] = hosts[:5]
    return out


def save(d: dict[str, Any]) -> dict[str, Any]:
    site = validate(d)
    sites = [s for s in load() if s["id"] != site["id"]]
    if len(sites) >= MAX_SITES:
        raise ValueError("too many sites")
    jsonfile.save(PATH, sites + [site])
    return site


def remove(site_id: str) -> bool:
    sites = load()
    keep = [s for s in sites if s["id"] != site_id]
    if len(keep) == len(sites):
        return False
    jsonfile.save(PATH, keep)
    return True


def check(d: dict[str, Any]) -> dict[str, Any]:
    """Live-validation for the settings screen: never throws, returns {ok, site|error}."""
    try:
        return {"ok": True, "site": validate(d), "error": ""}
    except (ValueError, TypeError) as e:
        return {"ok": False, "site": None, "error": str(e)[:200]}


def summary() -> list[dict[str, Any]]:
    """A compact list for a settings screen: id, name, host and whether regexes are configured."""
    rows = []
    for s in load():
        host = urllib.parse.urlparse(s.get("search_url", "")).hostname or ""
        rows.append({"id": s["id"], "name": s.get("name", ""), "host": host,
                     "results_regex": bool(s.get("result_regex")), "download_regex": bool(s.get("download_regex")),
                     "extra_hosts": len(s.get("hosts") or [])})
    return rows


def export_text() -> str:
    """All custom sites as JSON text, for a settings backup."""
    return json.dumps(load(), indent=1, sort_keys=True)


def import_text(data: str, replace: bool = False) -> dict[str, Any]:
    """Import sites saved by `export_text()`. Adds to the current list unless `replace` is set."""
    try:
        rows = json.loads(data)
    except (TypeError, ValueError):
        raise ValueError("not a sites backup") from None
    if not isinstance(rows, list):
        raise ValueError("not a sites backup")
    sites, bad = [], []
    for r in rows:
        if not isinstance(r, dict):
            bad.append("a row was not a site")
            continue
        try:
            sites.append(validate(r))
        except (ValueError, TypeError) as e:
            bad.append(str(e)[:120])
    current = [] if replace else [s for s in load() if s["id"] not in {x["id"] for x in sites}]
    seen: set[str] = set()
    for s in sites:
        if s["id"] in seen:
            continue
        seen.add(s["id"])
        current.append(s)
    if len(current) > MAX_SITES:
        raise ValueError("too many sites")
    jsonfile.save(PATH, current)
    return {"added": len(sites), "skipped": bad, "total": len(current)}


def _hosts(site: dict[str, Any]) -> frozenset[str]:
    return frozenset([(urllib.parse.urlparse(site["search_url"]).hostname or "").lower(), *site.get("hosts", [])])


def _is_book(url: str) -> bool:
    return urllib.parse.urlparse(url).path.lower().rsplit(".", 1)[-1] in EXTS


def _text(s: str) -> str:
    return html.unescape(ob.TAG.sub("", s)).strip()


def parse(site: dict[str, Any], page: str, base: str, limit: int = 20) -> list[dict[str, str]]:
    """Result rows from a search page: by the site's own pattern, else every link to a book file."""
    hosts, rows, seen = _hosts(site), [], set()
    if site.get("result_regex"):
        found = [(m[0], m[1], m[2] if len(m) > 2 else "") for m in re.findall(site["result_regex"], page, re.S | re.I)]
    else:
        found = [(h, t, "") for h, t in HREF.findall(page) if _is_book(html.unescape(h).split("?")[0])]
    for link, title, author in found:
        link = urllib.parse.urljoin(base, html.unescape(link).strip())
        t = _text(title)
        if link in seen or not ob._host_ok(link, hosts):
            continue
        seen.add(link)
        if not t:
            t = urllib.parse.unquote(link.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        rows.append({"source": "site:" + site["id"], "id": link, "title": t[:160], "author": _text(author)[:100], "site": site["name"]})
        if len(rows) >= limit:
            break
    return rows


def search(site: dict[str, Any], query: str) -> list[dict[str, str]]:
    url = site["search_url"].replace("{q}", urllib.parse.quote(query.strip()[:100]))
    host = urllib.parse.urlparse(url).hostname or ""
    _public(host)
    page = ob._get(url, 2_000_000, hosts=_hosts(site)).decode("utf-8", "replace")
    return parse(site, page, url)


def search_all(query: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for s in load():
        try:
            rows += search(s, query)
        except (OSError, ValueError):
            continue  # one broken site must not hide the others
    return rows


def file_link(site: dict[str, Any], page_url: str) -> str:
    """The book file to download for a result: the result itself if it is a file, else found on its page."""
    if _is_book(page_url.split("?")[0]):
        return page_url
    page = ob._get(page_url, 2_000_000, hosts=_hosts(site)).decode("utf-8", "replace")
    if site.get("download_regex"):
        m = re.search(site["download_regex"], page, re.S | re.I)
        cands = [m.group(1)] if m else []
    else:
        cands = [h for h, _ in HREF.findall(page) if _is_book(html.unescape(h).split("?")[0])]
        cands.sort(key=lambda h: 0 if ".epub" in h.lower() else 1)  # prefer epub, the format the readers like best
    for c in cands:
        link = urllib.parse.urljoin(page_url, html.unescape(c).strip())
        if ob._host_ok(link, _hosts(site)):
            return link
    raise ValueError("no book file found on that page")


def fetch(site: dict[str, Any], ident: str, title: str, author: str, folder: Path, timeout: float = 90) -> Path:
    hosts = _hosts(site)
    if not ob._host_ok(ident, hosts):
        raise ValueError("not an allowed address")
    _public(urllib.parse.urlparse(ident).hostname or "")
    url = file_link(site, ident)
    _public(urllib.parse.urlparse(url).hostname or "")   # the file may sit on one of the site's other hosts
    ext = urllib.parse.urlparse(url).path.lower().rsplit(".", 1)[-1]
    if ext not in EXTS:
        ext = "epub"
    folder.mkdir(parents=True, exist_ok=True)
    stem, dst, n = ob.safe_stem(title, author), None, 0
    while dst is None or dst.exists():
        dst = folder / (stem + (f" ({n})" if n else "") + "." + ext)
        n += 1
    part = dst.with_name(dst.name + ".part")
    try:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=ob.UA), timeout=timeout) as r, open(part, "wb") as f:  # noqa: S310 - https + host checked
                if not ob._host_ok(r.geturl(), hosts):
                    raise OSError("the site sent us somewhere else")
                got = 0
                while chunk := r.read(1 << 20):
                    got += len(chunk)
                    if got > ob.MAX_BYTES:
                        raise ValueError("that file is bigger than 200 MB")
                    f.write(chunk)
        except (OSError, ValueError) as e:
            if "CERTIFICATE" not in str(e).upper():
                raise
            ob._curl(url, part, ob.MAX_BYTES, timeout, hosts)
        if part.stat().st_size < 2048:
            raise ValueError("the site gave no book")
        with open(part, "rb") as f:
            head = f.read(8).lstrip().lower()
        if head.startswith((b"<!doc", b"<html", b"<?xml", b"<head")) and ext != "txt":
            raise ValueError("the site gave a web page, not a book (it may need a login)")
        shutil.move(str(part), str(dst))
    finally:
        part.unlink(missing_ok=True)
    return dst
