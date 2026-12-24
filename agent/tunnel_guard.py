"""Keeps heavy traffic off the free Cloudflare tunnel.

Cloudflare's free tunnel is for web pages and small API calls, not for moving photo/video libraries or streaming films.
So everything that arrives through the tunnel (Cloudflare adds `cf-ray` / `cf-connecting-ip`) is held to this:

* no photo/video sync or camera import, no video conversion, no zip downloads, no uploads or downloads of media
  files, archives or disk images, and no ticketed video/audio streams;
* WHAT may go through is a per-kind setting (`tunnel_allow = "books,documents"` in config.toml, or the manager phone's
  Server > Tunnel rules screen): books, documents, photos, videos, audio, archives, apps, disks, sync (photo/camera upload
  traffic) and big (any request body over BODY_MAX / answer over ANSWER_MAX).  Default: books and documents only.
  Videos can now be switched on too, but the free Cloudflare tunnel's terms don't cover streaming video - at your own risk.
* the old `tunnel_heavy = "on"` still works (= every kind except videos);
* no request body over `BODY_MAX` and no answer over `ANSWER_MAX` unless "big" is allowed (a safety net for anything not named).

The home Wi-Fi and Tailscale are not affected.  The phone app mirrors these rules (Core.kt `Api.heavy`) and waits for
Wi-Fi/Tailscale instead of sending, so refused uploads do not even cross the tunnel first.

Run: python test_tunnel_guard.py
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

VIDEO_EXT = frozenset(".mp4 .m4v .mov .mkv .avi .webm .wmv .flv .mpg .mpeg .ts .m2ts .3gp .ogv".split())
VIDEO_REASON = ("video-over-tunnel: videos (and video streaming) are switched off for the free Cloudflare tunnel; "
                "use the home Wi-Fi or Tailscale, or allow them in Server > Tunnel rules")

# kind id -> (label for the settings screen, allowed by default)
CATEGORIES: dict[str, tuple[str, bool]] = {
    "books": ("Books (PDF, EPUB, comics, text)", True),
    "documents": ("Documents (Office files, notes, small files)", True),
    "photos": ("Photos and pictures", False),
    "audio": ("Music and audio files", False),
    "videos": ("Videos and video streams", False),
    "archives": ("Zip and other archives (also zip downloads)", False),
    "apps": ("Apps and installers (APK, EXE, MSI)", False),
    "disks": ("Disk images (ISO, IMG, VM disks)", False),
    "sync": ("Photo/camera sync and import traffic", False),
    "gps": ("GPS route files (GPX tracks from the T1000-E mesh)", False),
    "big": ("Any other big request or answer (over 1 MB / 4 MB)", False),
}
EXT_KIND = {}
for _kind, _exts in {
    "books": "pdf epub mobi azw azw3 cbz cbr djvu fb2 lit",
    "documents": "txt md rtf doc docx odt xls xlsx ods ppt pptx odp csv json xml html htm",
    "photos": "jpg jpeg png gif webp heic heif avif bmp tif tiff raw dng cr2 cr3 nef arw orf rw2",
    "audio": "mp3 flac wav m4a m4b aac ogg opus wma",
    "videos": "mp4 m4v mov mkv avi webm wmv flv mpg mpeg ts m2ts 3gp ogv",
    "archives": "zip 7z rar tar gz tgz bz2 xz",
    "apps": "apk exe msi dmg",
    "disks": "iso img vhd vhdx vmdk",
}.items():
    for _e in _exts.split():
        EXT_KIND["." + _e] = _kind

allowed: set[str] = {k for k, (_, on) in CATEGORIES.items() if on}


def set_allowed(kinds: Any) -> set[str]:  # noqa: ANN401
    """Replace the allowed kinds (unknown names are ignored); returns the new set."""
    global allowed
    allowed = {k for k in (kinds or []) if k in CATEGORIES}
    return allowed

def snapshot() -> set[str]:
    """Remember the current rules before a temporary change (a big import, for example)."""
    return set(allowed)


def restore(saved: Any) -> set[str]:  # noqa: ANN401
    """Put back rules saved by snapshot()."""
    return set_allowed(saved)


def describe(kind: str) -> dict[str, Any]:
    """One rule explained for the settings screen: its label, whether the tunnel allows it now, and why."""
    label, default_on = CATEGORIES.get(kind, (kind, False))
    on = kind in allowed
    if kind == "videos":
        why = "The free Cloudflare tunnel's terms don't cover video streaming - use Wi-Fi or Tailscale."
    elif kind in ("photos", "sync"):
        why = "Big photo/camera uploads are held back from the tunnel to protect it."
    elif default_on:
        why = "Small books and documents are fine over the tunnel."
    else:
        why = "Off by default; switch it on here if you really need it over the tunnel."
    return {"kind": kind, "label": label, "on": on, "default": default_on, "why": why}


def toggle_heavy() -> set[str]:
    """Toggle the 'heavy' categories (photos, audio, videos, archives, sync, big)."""
    global allowed
    heavy = {"photos", "audio", "videos", "archives", "sync", "big"}
    # We only toggle the heavy bits. Other bits stay as they were.
    for k in heavy:
        if k in allowed:
            allowed.remove(k)
        else:
            allowed.add(k)
    return allowed

def toggle_all() -> set[str]:
    """Toggle between 'all' (everything except videos) and 'standard' (books, documents only)."""
    global allowed
    # 'all' is everything except videos
    all_except_videos = set(CATEGORIES) - {"videos"}
    standard = {k for k, (_, on) in CATEGORIES.items() if k in ("books", "documents")}
    
    if allowed == standard:
        allowed = all_except_videos
    else:
        allowed = standard
    return allowed

toggle_standard = toggle_all  # the unified switch: 'all' (everything except videos) <-> 'standard' (books, documents only)


def toggle_videos() -> set[str]:
    """Switch ONLY video streaming through the tunnel on/off, leaving every other kind as it is."""
    global allowed
    if "videos" in allowed:
        allowed.discard("videos")
    else:
        allowed.add("videos")
    return allowed


def summary() -> dict[str, Any]:
    """A short, readable state for the manager apps: which mode is on and what that means."""
    standard = {k for k, (_, on) in CATEGORIES.items() if on}
    all_except_videos = set(CATEGORIES) - {"videos"}
    if allowed == standard:
        mode, label = "standard", "Books and documents only"
    elif allowed == all_except_videos:
        mode, label = "all", "Everything except videos"
    elif not allowed:
        mode, label = "none", "Nothing may cross the tunnel"
    else:
        mode, label = "custom", f"{len(allowed)} kinds allowed"
    return {"mode": mode, "label": label, "allowed": sorted(allowed), "videos": "videos" in allowed,
            "big": big_ok(), "count": len(allowed)}


def parse_allowed(value: Any, legacy_heavy: bool = False) -> set[str]:  # noqa: ANN401
    """config.toml `tunnel_allow` ("a,b" string or list); with `tunnel_heavy = on` and no tunnel_allow: everything but videos."""
    if isinstance(value, str) and value.strip().lower() == "none":
        return set()
    if value in (None, ""):
        if legacy_heavy:
            return set(CATEGORIES) - {"videos"}
        return {k for k, (_, on) in CATEGORIES.items() if on}
    items = value if isinstance(value, (list, tuple)) else str(value).replace(";", ",").split(",")
    return {i.strip().lower() for i in items if i.strip().lower() in CATEGORIES}


def settings() -> list[dict[str, Any]]:
    """What the settings screens show: one row per kind."""
    return [{"id": k, "label": lab, "allowed": k in allowed, "default": on} for k, (lab, on) in CATEGORIES.items()]


def kind_of_name(name: str) -> str:
    """The kind a file name belongs to ('' = unknown/other)."""
    base = name.rsplit("/", 1)[-1]
    return EXT_KIND.get("." + base.rsplit(".", 1)[-1].lower(), "") if "." in base else ""


def name_refused(name: str) -> bool:
    """True when this file name's kind may not go through the tunnel (used by the public share links)."""
    k = kind_of_name(name)
    return bool(k) and k not in allowed


def big_ok() -> bool:
    return "big" in allowed


BODY_MAX = 1 * 1024 * 1024
ANSWER_MAX = 4 * 1024 * 1024
SHARE_UPLOAD_MAX = 8 * 1024 * 1024  # most a public receive/upload link takes per file through the tunnel
REASON = ("heavy-over-tunnel: photos, videos and large files only go over the home Wi-Fi or Tailscale "
          "(the free Cloudflare tunnel is for small requests)")

HEAVY_PREFIXES = ("/v1/sync/chunk", "/v1/camera/download", "/v1/cloud/zip", "/v1/webfiles/zip", "/v1/media/video",
                  "/v1/upload", "/v1/webfiles/upload", "/v1/app/download", "/v1/app/desktop/file",
                  "/v1/app/desktop/zip", "/v1/manager/apps/upload")
HEAVY_RE = (re.compile(r"^/v1/library/[^/]+/upload"), re.compile(r"^/ui/m/"))
# thumbnails are a few KB: allowed even though they name a photo
LIGHT_RE = re.compile(r"^/v1/albums/[^/]+/thumb$|^/v1/albums/?$|^/v1/media/thumb$|^/v1/webfiles/thumb$|^/v1/camera/thumb/|^/v1/photos/"
                      r"|^/v1/files/thumb$|^/v1/immich/(people|assets)/[^/]+/thumb$")
FILE_PARAMS = ("path", "name", "rel")
# routes whose kind does not depend on a file name
PATH_KIND = (("/v1/sync/chunk", "sync"), ("/v1/camera/download", "sync"), ("/v1/cloud/zip", "archives"), ("/v1/webfiles/zip", "archives"),
             ("/v1/media/video", "videos"), ("/ui/m/", "videos"), ("/v1/app/download", "apps"), ("/v1/app/desktop/file", "apps"),
             ("/v1/app/desktop/zip", "apps"), ("/v1/manager/apps/upload", "apps"), ("/v1/mesh/routes", "gps"),
             ("/v1/ai/chat/attachment", "big"),  # chunked up to 1 GB: owner's big-file rule, never the free tunnel by default
             ("/v1/audiobooks/", "audio"), ("/v1/paperless/doc/", "documents"))  # the watch downloading an audiobook: a whole audio file, so the audio rule decides


def is_tunnel(scope: dict[str, Any]) -> bool:
    """True when Cloudflare brought this request (the headers only Cloudflare adds)."""
    names = {k.lower() for k, _ in (scope.get("headers") or [])}
    return b"cf-ray" in names or b"cf-connecting-ip" in names


def heavy_file(name: str) -> bool:
    """True when this name's kind is one that is NOT allowed through the tunnel right now."""
    return name_refused(name)


def is_video(name: str) -> bool:
    return kind_of_name(name) == "videos"


def video_refused(name: str = "") -> bool:
    """A video file / video stream is refused unless the 'videos' kind is switched on."""
    return "videos" not in allowed and (not name or is_video(name))


# Games (ROMs, BIOS) NEVER cross the tunnel, whatever the Tunnel rules say: only saves (small) may. Owner rule 2026-11-15.
# Home Wi-Fi (peer to peer on the LAN) or Tailscale only. The retro client also refuses on its side (first_private_server).
GAMES_LAN_ONLY = ("/v1/retro/roms/upload", "/v1/retro/roms/download", "/v1/retro/bios/upload", "/v1/retro/bios/download",
                  "/v1/retro/portmaster/file",   # 2026-12-17: PortMaster ports are games too
                  "/v1/retro/pcgame/file",       # 2026-12-18: PC game folders copied to a handheld
                  "/v1/retro/portmaster/bundle", "/v1/retro/pcgame/bundle")   # 2026-12-18: the same files, many at once
GAMES_REASON = ("games-over-tunnel: games and BIOS files only move over the home Wi-Fi or Tailscale, never the tunnel "
                "(saves are fine)")


def refuse(method: str, path: str, query: bytes | str = b"", body_len: int = 0) -> str:
    """"" when a tunnel request is fine, else the reason it is not."""
    if path.split("?", 1)[0].startswith(GAMES_LAN_ONLY):
        return GAMES_REASON
    if body_len > BODY_MAX and "big" not in allowed:
        return REASON
    path = path.split("?", 1)[0]
    if LIGHT_RE.match(path):
        return ""
    q = urllib.parse.parse_qs(query.decode("latin-1") if isinstance(query, bytes) else query)
    names = [v for key in FILE_PARAMS for v in q.get(key, [])]
    kinds: set[str] = set()
    for prefix, kind in PATH_KIND:
        if path.startswith(prefix):
            kinds.add(kind)
    if re.match(r"^/v1/library/video/", path):
        kinds.add("videos")
    for nm in names:
        k = kind_of_name(nm)
        if k:
            kinds.add(k)
    if "videos" in kinds and "videos" not in allowed:
        return VIDEO_REASON
    bad = sorted(k for k in kinds if k not in allowed)
    if bad:
        return REASON + f" [{', '.join(bad)} not allowed - change it in Server > Tunnel rules]"
    # an upload route with a name we can't classify counts as "big"
    if not kinds and "big" not in allowed and (path.startswith(HEAVY_PREFIXES) or any(r.match(path) for r in HEAVY_RE)):
        return REASON
    return ""


def request_kinds(path: str, query: bytes | str = b"") -> set[str]:
    """The kinds a request clearly is (route + file names in the query); empty = unknown."""
    path = path.split("?", 1)[0]
    q = urllib.parse.parse_qs(query.decode("latin-1") if isinstance(query, bytes) else query)
    kinds = {kind for prefix, kind in PATH_KIND if path.startswith(prefix)}
    if re.match(r"^/v1/library/video/", path):
        kinds.add("videos")
    kinds |= {k for key in FILE_PARAMS for v in q.get(key, []) if (k := kind_of_name(v))}
    return kinds


def answer_too_big(size: int, path: str = "", query: bytes | str = b"") -> bool:
    """Answers over ANSWER_MAX are refused unless 'big' is allowed or the request clearly asked for an allowed kind (a big book)."""
    if size <= ANSWER_MAX or "big" in allowed:
        return False
    kinds = request_kinds(path, query)
    return not (kinds and kinds <= allowed)
