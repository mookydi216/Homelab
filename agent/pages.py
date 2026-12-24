"""Saved pages: send a link to the server (from the phone's share menu) and it keeps a self-contained copy to read later.

The server downloads the page itself, so it is kept even if the site changes or goes away. What is stored is one HTML
file: scripts, frames and event handlers removed, style sheets and pictures put inside it (small ones). Pure logic
plus a small folder, so it is unit-testable. Only http(s) links to public addresses are fetched - never the owner's
own network (a paired device must not be able to use the server to reach routers, NAS boxes or localhost).
"""

from __future__ import annotations

import base64
import html as html_mod
import http.client
import ipaddress
import json
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

PAGE_MAX = 6 * 1024 * 1024        # the page itself
CSS_MAX = 400 * 1024              # one style sheet
IMG_MAX = 1536 * 1024             # one picture
TOTAL_MAX = 16 * 1024 * 1024      # the finished file
IMG_COUNT_MAX = 60
TIMEOUT = 40  # slow sites (some take 10+ s to answer) still save; the phone waits up to 90 s
UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36 HomelabPages"
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")


class PageError(ValueError):
    pass


def _own_network(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Not a public website's address. `is_global` also catches 100.64.0.0/10, where the owner's VPN devices live."""
    return not ip.is_global or ip.is_multicast or ip.is_reserved


def check_url(url: str, allow_private: bool = False, proxy: str | None = None, allow_onion: bool = False) -> str:
    """The URL if it is a public http(s) address, else PageError.

    2026-11-30: Tor links use a SOCKS proxy. The proxy does the DNS lookup, so this server must not resolve the
    hostname itself; an .onion name is only accepted in that mode. IP literals are still checked locally.
    """
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise PageError("that is not a web link (http or https)")
    if u.username or u.password:
        raise PageError("links with a user name or password are not fetched")
    host = str(u.hostname).lower().rstrip(".")
    if host.endswith(".onion") and not allow_onion:
        raise PageError("Tor addresses are only saved from the Tor browser screen")
    if not allow_private:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and _own_network(ip):
            raise PageError("that address is on a private network; only public websites are saved")
        if not proxy and ip is None:   # with a proxy this server never resolves the name - Tor does
            try:
                infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), type=socket.SOCK_STREAM)
            except OSError:
                raise PageError("can't find that web address") from None
            for info in infos:
                if _own_network(ipaddress.ip_address(info[4][0])):
                    raise PageError("that address is on a private network; only public websites are saved")
    return u.geturl()


class _NoFollow(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:  # noqa: ANN401 - we follow redirects ourselves, checking each one
        return None


def fetch(url: str, limit: int, allow_private: bool = False, types: tuple[str, ...] | None = None,
          proxy: str | None = None, allow_onion: bool = False) -> tuple[str, str, bytes]:
    """(final url, content type, body). Follows up to 5 redirects, checking each address."""
    handlers: list[Any] = [_NoFollow]
    if proxy:   # 2026-11-30: Tor's SOCKS port, for pages and their pictures/styles (PySocks, installed in the venv)
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    for _ in range(6):
        url = check_url(url, allow_private, proxy, allow_onion)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*;q=0.5"})
        try:
            r = opener.open(req, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            raise PageError(f"the site answered {e.code}") from None
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise PageError(f"could not download it ({getattr(e, 'reason', e)})") from None
        with r:
            ctype = (r.headers.get_content_type() or "").lower()
            if types is not None and not any(ctype.startswith(t) for t in types):
                raise PageError(f"that link is a {ctype or 'file'}, not a web page")
            try:
                body = r.read(limit + 1)
            except (OSError, http.client.HTTPException) as e:  # a read that stalls or stops half way
                raise PageError(f"could not download it ({e})") from None
            if len(body) > limit:
                raise PageError("that is too big to save")
            charset = r.headers.get_content_charset() or ""
            return url, ctype + (f";{charset}" if charset else ""), body
    raise PageError("too many redirects")


def _decode(body: bytes, ctype: str) -> str:
    cs = ctype.partition("charset=")[2] if "charset=" in ctype else ctype.partition(";")[2]
    if not cs:
        m = re.search(rb"<meta[^>]+charset=[\"']?([A-Za-z0-9_-]+)", body[:4096], re.I)
        cs = m.group(1).decode() if m else "utf-8"
    try:
        return body.decode(cs, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def _join(base: str, link: str) -> str:
    try:
        return urllib.parse.urljoin(base, link)
    except ValueError:  # "http://[x": keep it as the page wrote it
        return link


def snapshot(url: str, body: bytes, ctype: str, allow_private: bool = False,
             proxy: str | None = None, allow_onion: bool = False) -> tuple[str, str]:
    """(title, one self-contained html page)."""
    text = _decode(body, ctype)
    if not ctype.startswith(("text/html", "application/xhtml")):
        title = url
        return title, _wrap(url, title, f"<pre style='white-space:pre-wrap'>{html_mod.escape(text)}</pre>")
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    title = html_mod.unescape(re.sub(r"\s+", " ", m.group(1)).strip()) if m else ""
    title = title[:160] or urllib.parse.urlsplit(url).hostname or url
    text = re.sub(r"(?is)<!--.*?-->", "", text)
    text = re.sub(r"(?is)<(script|iframe|object|embed|noscript|template)\b.*?</\1\s*>", "", text)
    text = re.sub(r"(?is)<(script|iframe|object|embed|base)\b[^>]*/?>", "", text)
    text = re.sub(r"""(?is)\s(on[a-z]+|srcdoc|formaction)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", "", text)
    text = re.sub(r"""(?is)\s(href|src|action)\s*=\s*(["']?)\s*javascript:[^"'>\s]*\2""", "", text)
    state = {"bytes": len(text), "imgs": 0}

    def inline_css(match: re.Match[str]) -> str:
        tag = match.group(0)
        if not re.search(r"""rel\s*=\s*["']?[^"'>]*stylesheet""", tag, re.I):
            return ""
        h = re.search(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", tag, re.I)
        if not h:
            return ""
        try:
            href = urllib.parse.urljoin(url, html_mod.unescape(h.group(1) or h.group(2) or h.group(3) or ""))
            _, ct, css = fetch(href, CSS_MAX, allow_private, ("text/css", "text/plain", "application/octet-stream"), proxy, allow_onion)
        except ValueError:  # PageError, or an address that cannot be read: the page is kept without it
            return ""
        css_text = _decode(css, ct).replace("</style", "<\\/style")
        css_text = re.sub(r"""url\(\s*(["']?)(?!data:|https?:|//|#)([^)"']+)\1\s*\)""",
                          lambda u: f"url({_join(href, u.group(2))})", css_text)
        state["bytes"] += len(css_text)
        return f"<style>{css_text}</style>" if state["bytes"] < TOTAL_MAX else ""

    text = re.sub(r"(?is)<link\b[^>]*>", inline_css, text)

    def picture_of(tag: str) -> tuple[re.Match[str] | None, str]:
        s = re.search(r"""\ssrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", tag, re.I)
        return s, html_mod.unescape(s.group(1) or s.group(2) or s.group(3) or "") if s else ""

    def get_img(src: str) -> tuple[str, bytes] | None:
        try:
            _, ct, img = fetch(urllib.parse.urljoin(url, src), IMG_MAX, allow_private, ("image/",), proxy, allow_onion)
            return ct, img
        except ValueError:
            return None

    # a few pictures at a time: one after the other, a page with many pictures took longer than the phone waits
    wanted = [src for _, src in (picture_of(m.group(0)) for m in re.finditer(r"(?is)<img\b[^>]*>", text)) if src and not src.startswith("data:")]
    wanted = list(dict.fromkeys(wanted[:IMG_COUNT_MAX]))
    with ThreadPoolExecutor(6) as pool:
        pictures = dict(zip(wanted, pool.map(get_img, wanted)))

    def inline_img(match: re.Match[str]) -> str:
        tag = match.group(0)
        s, src = picture_of(tag)
        tag = re.sub(r"""(?is)\s(srcset|sizes|loading)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", "", tag)
        if not s:
            return tag
        if src.startswith("data:") or state["imgs"] >= IMG_COUNT_MAX or state["bytes"] > TOTAL_MAX - IMG_MAX:
            return tag
        state["imgs"] += 1
        if pictures.get(src) is None:
            return tag
        ct, img = pictures[src]
        state["bytes"] += len(img) * 4 // 3
        data = "data:" + ct.partition(";")[0] + ";base64," + base64.b64encode(img).decode()
        return tag.replace(s.group(0), f' src="{data}"', 1)

    text = re.sub(r"(?is)<img\b[^>]*>", inline_img, text)
    # links stay clickable but point at the original site
    text = re.sub(r"""(?is)(\shref\s*=\s*)(["'])(?!#|https?:|mailto:|tel:)([^"']*)\2""",
                  lambda m: f'{m.group(1)}{m.group(2)}{_join(url, html_mod.unescape(m.group(3)))}{m.group(2)}', text)
    return title, _wrap(url, title, text, full=True)


def _wrap(url: str, title: str, inner: str, full: bool = False) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M")
    bar = (f"<div style=\"font:12px sans-serif;background:#eee;color:#333;padding:6px 10px;border-bottom:1px solid #ccc\">"
           f"Saved {stamp} from {html_mod.escape(url)}</div>")
    if full and re.search(r"(?i)<body\b", inner):
        inner = re.sub(r"(?i)(<body\b[^>]*>)", lambda m: m.group(1) + bar, inner, count=1)
        if not re.search(r"(?i)<meta[^>]+charset", inner):
            inner = re.sub(r"(?i)(<head\b[^>]*>)", r'\1<meta charset="utf-8">', inner, count=1) if re.search(r"(?i)<head\b", inner) else '<meta charset="utf-8">' + inner
        return inner
    return (f"<!doctype html><html><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{html_mod.escape(title)}</title></head><body>{bar}{inner}</body></html>")


class PageStore:
    """One folder per owner: `<id>.html` and `<id>.json` (url, title, when, size)."""

    def __init__(self, root: Path, allow_private: bool = False, proxy: str | None = None,
                 allow_onion: bool = False) -> None:
        self.root, self.allow_private = Path(root), allow_private
        self.proxy, self.allow_onion = proxy, allow_onion

    def _dir(self, owner: str) -> Path:
        d = self.root / (re.sub(r"[^A-Za-z0-9._-]", "_", owner)[:64] or "_")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save(self, owner: str, url: str) -> dict[str, Any]:
        final, ctype, body = fetch(url, PAGE_MAX, self.allow_private, TEXT_TYPES, self.proxy, self.allow_onion)
        title, page = snapshot(final, body, ctype, self.allow_private, self.proxy, self.allow_onion)
        data = page.encode("utf-8")
        if len(data) > TOTAL_MAX:
            raise PageError("that page is too big to save")
        pid = f"{int(time.time() * 1000):x}{secrets.token_hex(2)}"
        d = self._dir(owner)
        meta = {"id": pid, "url": final, "title": title, "saved": int(time.time()), "size": len(data)}
        (d / f"{pid}.html").write_bytes(data)
        (d / f"{pid}.json").write_text(json.dumps(meta), encoding="utf-8")
        return meta

    def list(self, owner: str, q: str = "") -> list[dict[str, Any]]:
        out = []
        words = [w for w in q.lower().split() if w]
        for f in self._dir(owner).glob("*.json"):
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if words and not all(w in (m.get("title", "") + " " + m.get("url", "")).lower() for w in words):
                continue
            out.append(m)
        return sorted(out, key=lambda m: -m.get("saved", 0))

    def _path(self, owner: str, pid: str, ext: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{6,24}", pid):
            raise PageError("bad page id")
        return self._dir(owner) / f"{pid}.{ext}"

    def read(self, owner: str, pid: str) -> bytes:
        p = self._path(owner, pid, "html")
        if not p.is_file():
            raise FileNotFoundError(pid)
        return p.read_bytes()

    def delete(self, owner: str, pid: str) -> bool:
        gone = False
        for ext in ("html", "json"):
            p = self._path(owner, pid, ext)
            if p.exists():
                p.unlink()
                gone = True
        return gone


# --------------------------------------------------------------------------- status helpers
def host_of(url: str) -> str:
    """The host name of a saved page's URL, for a list row."""
    return urllib.parse.urlsplit(str(url or "")).hostname or "?"


def page_line(meta: dict[str, Any]) -> str:
    """One line for a saved page: title, host and size."""
    m = meta or {}
    title = str(m.get("title") or m.get("url") or "Untitled")[:60]
    size = int(m.get("size") or 0)
    kb = size / 1024
    sz = f"{kb / 1024:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"
    return f"{title} - {host_of(m.get('url'))} - {sz}"


def saved_ago(meta: dict[str, Any], now: float | None = None) -> str:
    """Plain 'how long ago' text for a saved page."""
    saved = float((meta or {}).get("saved") or 0)
    if not saved:
        return "unknown"
    now = time.time() if now is None else now
    days = max(0, int((now - saved) / 86400))
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def pages_summary(pages: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for saved pages: count, total size and a one-liner."""
    rows = pages or []
    total = sum(int(p.get("size") or 0) for p in rows)
    mb = total / 1024 / 1024
    return {"count": len(rows), "bytes": total,
            "text": f"{len(rows)} saved page{'s' if len(rows) != 1 else ''} ({mb:.1f} MB)"}


def match_pages(pages: list[dict[str, Any]], words: list[str]) -> list[dict[str, Any]]:
    """Saved pages whose title or URL holds every search word (case-insensitive)."""
    w = [str(x).lower() for x in (words or []) if str(x).strip()]
    if not w:
        return list(pages or [])
    return [p for p in (pages or []) if all(x in (str(p.get("title", "")) + " " + str(p.get("url", ""))).lower() for x in w)]
