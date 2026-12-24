"""The media library (R23, R18): movies, music, books and manga found in the folders the owner chose.

`[library]` in config.toml names the folders (`movies = ["D:/Movies"]`, `music = [...]`, `books = [...]`,
`manga = [...]`); without it the usual user folders are used (Videos, Music, Documents/Books, Books/Manga).
Manga chapters are a separate kind so a chapter never appears as a book in the phone's Books tab. Items are
given a short id made from where they are, so the browser never sends a path and nothing outside the folders
is reachable. Pure logic: a scan of folders, a lookup by id, a filename-to-title cleaner, an srt -> vtt converter.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

KINDS: dict[str, frozenset[str]] = {
    "movies": frozenset({"mp4", "m4v", "mkv", "webm", "mov", "avi", "ogv", "ts", "wmv"}),
    "music": frozenset({"mp3", "flac", "m4a", "m4b", "aac", "ogg", "opus", "wav", "wma"}),  # m4b = audiobook (same container as m4a)
    "books": frozenset({"pdf", "epub", "fb2", "mobi", "azw3", "azw", "djvu", "djv", "cbz", "cbr", "cb7", "rar", "zip", "txt",
                        "prc", "docx", "odt", "rtf", "md", "markdown", "lit", "chm", "pdb", "lrf", "fbz", "htmlz", "txtz"}),
    # Manga chapters live in their own library (one tile per series on the phone), never in Books.
    "manga": frozenset({"cbz", "cbr", "cb7", "pdf", "zip"}),
    # 2026-11-22 (owner): YouTube downloads are their own library, apart from films and series.
    "youtube": frozenset({"mp4", "m4v", "mkv", "webm", "mov"}),
}
COVERS = ("cover.jpg", "cover.png", "folder.jpg", "folder.png", "poster.jpg", "poster.png", "front.jpg")
MIME = {
    "mp4": "video/mp4", "m4v": "video/mp4", "mkv": "video/x-matroska", "webm": "video/webm", "mov": "video/quicktime",
    "avi": "video/x-msvideo", "ogv": "video/ogg", "ts": "video/mp2t", "wmv": "video/x-ms-wmv",
    "mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "m4b": "audio/mp4", "aac": "audio/aac", "ogg": "audio/ogg",
    "opus": "audio/ogg", "wav": "audio/wav", "wma": "audio/x-ms-wma",
    "pdf": "application/pdf", "epub": "application/epub+zip", "fb2": "application/x-fictionbook+xml",
    "mobi": "application/x-mobipocket-ebook", "azw3": "application/vnd.amazon.ebook", "djvu": "image/vnd.djvu",
    "cbz": "application/vnd.comicbook+zip", "cbr": "application/vnd.comicbook-rar", "zip": "application/zip",
    "rar": "application/vnd.rar", "prc": "application/x-mobipocket-ebook",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "odt": "application/vnd.oasis.opendocument.text",
    "rtf": "application/rtf", "md": "text/markdown; charset=utf-8", "txt": "text/plain; charset=utf-8",
    "jpg": "image/jpeg", "png": "image/png", "vtt": "text/vtt; charset=utf-8",
}
SCAN_EVERY = 60.0
AUDIOBOOKS = "audiobooks"  # cache key for `Library.audiobooks` (not a library kind of its own)
MAX_ITEMS = 20000


def default_dirs() -> dict[str, list[str]]:
    home = Path(os.path.expanduser("~"))
    pick = lambda *names: [str(home / n) for n in names if (home / n).is_dir()]  # noqa: E731
    books = pick("Documents/Books", "Books", "Documents/Ebooks")
    return {"movies": pick("Videos", "Movies"), "music": pick("Music"), "books": books,
            "manga": [str(Path(b) / "Manga") for b in books if (Path(b) / "Manga").is_dir()]}


def clean_title(name: str) -> str:
    """'The.Movie.2019.1080p.BluRay.x264' -> 'The Movie (2019)'."""
    stem = name.rsplit(".", 1)[0] if "." in name else name
    stem = re.sub(r"[\[(][^\])]*[\])]", " ", stem)  # [group] (tags)
    year = re.search(r"(?<!\d)(19[2-9]\d|20[0-4]\d)(?!\d)", stem)
    if year:
        stem = stem[:year.start()]
    stem = re.sub(r"\b(2160p|1080p|720p|480p|bluray|brrip|webrip|web-dl|hdrip|dvdrip|x264|x265|h264|h265|hevc|aac|ac3|dts)\b.*$",
                  " ", stem, flags=re.I)
    stem = re.sub(r"[._]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -")
    return (stem or name) + (f" ({year.group(1)})" if year and stem else "")


def srt_to_vtt(text: str) -> str:
    """SubRip -> WebVTT, which is what <track> needs."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(\d\d:\d\d:\d\d),(\d\d\d)", r"\1.\2", text)
    return "WEBVTT\n\n" + text


class Library:
    def __init__(self, dirs: dict[str, list[str]] | None = None) -> None:
        self.dirs: dict[str, list[Path]] = {}
        for kind in KINDS:
            roots = (dirs or {}).get(kind) or []
            self.dirs[kind] = [Path(os.path.expanduser(r)).resolve() for r in roots if r]
        # Older installs have no [library].manga: keep using the existing Books/Manga folder so the
        # dedicated Manga tab works straight away without moving any downloaded chapters.
        if not self.dirs["manga"] and self.dirs["books"]:
            self.dirs["manga"] = [self.dirs["books"][0] / "Manga"]
        if not self.dirs["youtube"]:
            yt = Path.home() / "YouTube"
            yt.mkdir(exist_ok=True)
            self.dirs["youtube"] = [yt.resolve()]
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._paths: dict[str, dict[str, Path]] = {}
        self._generation: dict[str, int] = {}   # cache version for lookups that reuse a scan's rows
        self._missing: dict[tuple[str, str], float] = {}   # per-id negative cache (MEDIA-11)
        self._audio_idx: dict[Path, tuple[float, dict[str, list[tuple[Path, str, int]]]]] = {}
        # 2026-11-26: audiobooks whose release name differs from the e-book's file name. Filled by
        # `_link_audiobooks` on each books scan, so a finished download connects itself with no app action.
        self._fuzzy: dict[str, list[tuple[str, Path, str, int]]] = {}   # book id -> [(label, path, ext, size)]
        self._fuzzy_audio: dict[str, tuple[str, str]] = {}              # audio path -> (book id, label)
        self._rescanning: set[str] = set()      # kinds with a background scan running
        self._lock = threading.Lock()
        self.join_dir: Path | None = None   # set by routes_library: where multi-part audiobooks are joined (audio_join)

    @staticmethod
    def make_id(root: Path, rel: str) -> str:
        return hashlib.sha1(f"{root}|{rel}".encode()).hexdigest()[:16]

    @staticmethod
    def safe_folder(root: Path, name: str) -> Path:
        """A subfolder of `root` for "collections" (owner request: group books of the same series in
        a folder) - sanitized, and resolved to make sure `../` or an absolute-looking name can't land
        outside `root`. An empty name is `root` itself (move back out of any collection)."""
        clean = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" ./\\")[:80]
        dest = (root / clean) if clean else root
        resolved = dest.resolve()
        if resolved != root and root not in resolved.parents:
            raise ValueError("bad folder name")
        return resolved

    def enabled(self, kind: str) -> bool:
        return any(r.is_dir() for r in self.dirs.get(kind, []))

    def _path(self, kind: str, item_id: str) -> Path | None:
        """A known id's path, read under the same lock that publishes `_paths` (INC-01)."""
        with self._lock:
            return self._paths.get(kind, {}).get(item_id)

    def _retry_missing(self, kind: str, item_id: str) -> bool:
        """MEDIA-11: an unknown id gets its own rescan at most once every 30 s, so a file added now does not
        stay invisible because some other bogus id used the old global per-kind throttle."""
        now = time.time()
        with self._lock:
            if now - self._missing.get((kind, item_id), 0.0) <= 30:
                return False
            self._missing[(kind, item_id)] = now
            if len(self._missing) > 200:   # bogus ids must not grow forever either
                for old in sorted(self._missing, key=self._missing.get)[:100]:
                    self._missing.pop(old, None)
        return True

    def scan_version(self, kind: str) -> int:
        """Version of a cached scan, so derived caches can key on a generation instead of a list object."""
        with self._lock:
            return self._generation.get(kind, 0)

    def invalidate(self, kind: str | None = None) -> None:
        """A successful file mutation changed the library: make the next lookup rescan it (MEDIA-11)."""
        with self._lock:
            keys = [kind] if kind else list(dict.fromkeys([*self._cache, AUDIOBOOKS]))
            if kind == "books":
                keys = ["books", AUDIOBOOKS]   # the audiobook index is built from the books walk
            for k in keys:
                self._cache.pop(k, None)
                self._paths.pop(k, None)
                self._generation[k] = self._generation.get(k, 0) + 1
                for key in [key for key in self._missing if key[0] == k]:
                    self._missing.pop(key, None)
            if kind in (None, "books"):
                self._audio_idx.clear()
                self._fuzzy.clear()
                self._fuzzy_audio.clear()

    def scan(self, kind: str, force: bool = False) -> list[dict[str, Any]]:
        """Every item of this kind (cached for a minute). The result never holds a real path.
        Review C1/C2 (2026-11-24): once a minute has passed, the cached list is still answered at once and a fresh
        scan runs in the background (one per kind) - a walk of the USB disk used to hold up the request that asked."""
        if kind not in KINDS:
            return []
        with self._lock:
            hit = self._cache.get(kind)
            if hit and not force:
                if time.time() - hit[0] < SCAN_EVERY:
                    return hit[1]
                if kind not in self._rescanning:
                    self._rescanning.add(kind)
                    threading.Thread(target=self._rescan, args=(kind,), name=f"scan-{kind}", daemon=True).start()
                return hit[1]
        return self._scan_now(kind)

    def _rescan(self, kind: str) -> None:
        try:
            self._scan_now(kind)
        except Exception:  # noqa: BLE001 - the old list stays; the next request tries again
            pass
        finally:
            with self._lock:
                self._rescanning.discard(kind)

    def _scan_now(self, kind: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        paths: dict[str, Path] = {}
        exts = KINDS[kind]
        for root in self.dirs.get(kind, []):
            if not root.is_dir():
                continue
            # Owner request: manga chapters are NOT books. The manga downloader saves under Books/Manga,
            # so hide that subfolder from the Books scan; the "manga" kind scans it as its own library.
            skip = ""
            if kind == "books":
                try:
                    from manga import directory as manga_directory
                    md = manga_directory().resolve()
                    if md != root and root in md.parents:
                        skip = md.relative_to(root).as_posix()
                except Exception:  # noqa: BLE001 - if manga is unavailable, the Books list stays as before
                    pass
            # a book's own audiobook (owner request, 2026-11-10: "audio book can be added by putting
            # a audio file inside the book folder whit the same name"): same name, any audio
            # extension - shown on the book, not as a separate library item. See `_pick_audio`.
            if kind == "books":
                self._index_audio(root, fresh=True)   # for _link_audiobooks below
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                base = Path(dirpath)
                folder = base.relative_to(root).as_posix() if base != root else ""
                inside = folder + "/" if folder else ""
                dirnames[:] = sorted(d for d in dirnames if not d.startswith((".", "$")) and (not skip or inside + d != skip))
                for fn in sorted(filenames):
                    ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
                    if ext not in exts or fn.startswith(".") or len(out) >= MAX_ITEMS:
                        continue
                    f = base / fn
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    iid = self.make_id(root, inside + fn)
                    paths[iid] = f
                    item = {"id": iid, "name": fn, "title": clean_title(fn) if kind == "movies" else re.sub(r"\s*\[[\w-]{11}\]$", "", fn.rsplit(".", 1)[0]) if kind == "youtube" else fn.rsplit(".", 1)[0],
                            "ext": ext, "size": st.st_size, "mtime": int(st.st_mtime),
                            "folder": folder, "root": root.name or str(root)}
                    out.append(item)
        if kind == "books":
            self._link_audiobooks(out, paths)   # before the list is published: others cache what they derive from it
        with self._lock:
            self._cache[kind] = (time.time(), out)
            self._paths[kind] = paths
            self._generation[kind] = self._generation.get(kind, 0) + 1
        return out

    def recent(self, kind: str, limit: int = 20) -> dict[str, Any]:
        """The newest additions to a library: same rows as scan(), sorted by file date, newest first."""
        rows = self.scan(kind)
        newest = sorted(rows, key=lambda x: int(x.get("mtime") or 0), reverse=True)[:max(1, min(int(limit), 200))]
        return {"kind": kind, "items": newest, "count": len(newest), "total": len(rows)}

    def find_by_name(self, kind: str, query: str, limit: int = 50) -> dict[str, Any]:
        """Find library items by a few words of their title / file name (for the app's search box)."""
        words = [w for w in re.split(r"\W+", str(query or "").lower()) if len(w) >= 2]
        if not words:
            return {"kind": kind, "query": str(query or ""), "items": [], "count": 0}
        hits = []
        for row in self.scan(kind):
            hay = f"{row.get('title', '')} {row.get('name', '')} {row.get('folder', '')}".lower()
            if all(w in hay for w in words):
                hits.append(row)
                if len(hits) >= max(1, min(int(limit), 200)):
                    break
        return {"kind": kind, "query": str(query or ""), "items": hits, "count": len(hits)}

    def stats(self, kind: str) -> dict[str, Any]:
        """Small library summary: how many items, how many bytes, the biggest kinds."""
        rows = self.scan(kind)
        by_ext: dict[str, dict[str, int]] = {}
        total = 0
        for row in rows:
            ext = str(row.get("ext") or "other")
            slot = by_ext.setdefault(ext, {"count": 0, "bytes": 0})
            slot["count"] += 1
            slot["bytes"] += int(row.get("size") or 0)
            total += int(row.get("size") or 0)
        return {"kind": kind, "items": len(rows), "bytes": total,
                "by_ext": dict(sorted(by_ext.items(), key=lambda kv: kv[1]["bytes"], reverse=True))}

    def random_pick(self, kind: str, count: int = 1, seed: Any = None) -> dict[str, Any]:
        """A few random items for a 'surprise me' button. `seed` makes it repeatable (tests / a daily pick)."""
        import random
        rows = self.scan(kind)
        rng = random.Random(seed)
        n = max(1, min(int(count), 20, len(rows) or 1))
        return {"kind": kind, "items": rng.sample(rows, n) if rows else [], "count": min(n, len(rows))}

    def group_by_folder(self, kind: str) -> dict[str, Any]:
        """Items grouped under their folder (a shelf / album view), biggest groups first."""
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in self.scan(kind):
            groups.setdefault(row.get("folder", "") or "Root", []).append(row)
        out = [{"folder": k, "count": len(v), "items": v} for k, v in groups.items()]
        out.sort(key=lambda g: (-g["count"], g["folder"].lower()))
        return {"kind": kind, "groups": out, "count": len(out)}

    def find(self, kind: str, item_id: str) -> Path | None:
        """The file for an id - only if it is still inside one of the chosen folders (links resolved)."""
        if not re.fullmatch(r"[0-9a-f]{16}", item_id or ""):
            return None
        # review C2: an id already known is used as is (every 4 MB piece of a film asks again); only an unknown id
        # waits for a scan. MEDIA-11: the forced retry is per id, not one global 30 s window per kind.
        f = self._path(kind, item_id)
        if f is None:
            self.scan(kind)
            f = self._path(kind, item_id)
            if f is None and kind in self._cache and self._retry_missing(kind, item_id):
                self.scan(kind, force=True)   # added since the last scan
                f = self._path(kind, item_id)
        if f is None:
            return None
        try:
            real = f.resolve()
        except OSError:
            return None
        if real.is_file() and any(r == real.parent or r in real.parents for r in self.dirs.get(kind, [])):
            return real
        return None

    def cover_for(self, path: Path) -> Path | None:
        for name in COVERS:
            c = path.parent / name
            if c.is_file():
                return c
        return None

    def subtitle_for(self, path: Path) -> Path | None:
        """The film's subtitles: "<name>.srt" first, then the language-tagged ones the subtitle fetcher and the download
        sorter write ("<name>.pt.srt", Portuguese first, then Brazilian Portuguese, then English)."""
        for ext in ("vtt", "srt"):
            s = path.with_suffix("." + ext)
            if s.is_file():
                return s
        tagged = subtitles_for(path)
        return next((p for lang in ("pt", "pt-BR", "en") for lg, p in tagged if lg == lang), tagged[0][1] if tagged else None)

    @staticmethod
    def _stem_key(name: str) -> str:
        """How two file names are compared when pairing a book with its audiobook: the name without
        its extension, ignoring case and stray spaces ("Heavens river(4)" == "heavens River (4)")."""
        return re.sub(r"\s+", "", name.rpartition(".")[0]).casefold()

    def _book_id(self, path: Path) -> str:
        """The library id of a book path, for a fuzzy audio link lookup."""
        for root in self.dirs.get("books", []):
            try:
                if root == path or root in path.parents:
                    return self.make_id(root, path.relative_to(root).as_posix())
            except (OSError, ValueError):
                continue
        return ""

    def _joined_replacements(self) -> dict[str, tuple[Path, str, int]]:
        """Resolved part path -> ready joined audiobook file.

        A chapter set is listed once in `/v1/audiobooks` after ffmpeg joins it, but the books scan
        reads the original files straight from the audio index. Without this map the e-book keeps
        every tiny part as a separate "version" and Play audiobook streams only one chapter
        (owner 2026-11-26: HG #6 showed 72 MP3s instead of its 309 MB joined audiobook). Reading
        the few join sidecars is cheap and never starts a join or touches the originals.
        """
        if self.join_dir is None:
            return {}
        try:
            import audio_join
            metas = sorted(self.join_dir.glob("*.json"))
        except (ImportError, OSError):
            return {}
        out: dict[str, tuple[Path, str, int]] = {}
        for meta in metas:
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                parts = [Path(p) for p in data.get("parts") or []]
                if len(parts) < 2 or data.get("sig") != audio_join._sig(parts):
                    continue
                for f in sorted(self.join_dir.glob(meta.stem + ".*")):
                    ext = f.suffix.lower().lstrip(".")
                    if ext in ("json", "lock", "txt", "ffmeta", "part") or not f.is_file():
                        continue
                    size = f.stat().st_size
                    if size <= 0:
                        continue
                    joined = f.resolve()
                    for p in parts:
                        try:
                            out[str(p.resolve())] = (joined, ext, size)
                        except OSError:
                            continue
                    break
            except Exception:  # noqa: BLE001 - a bad sidecar only removes one convenience link
                continue
        return out

    def _link_audiobooks(self, rows: list[dict[str, Any]], paths: dict[str, Path]) -> None:
        """Connect audiobooks whose file name differs from the e-book's (owner 2026-11-26).

        Exact same-name files were already handled in `audio_for` and always take priority. This
        pass adds a conservative title match plus the title remembered by a "grab audiobook for this
        book" action, and decorates both the book rows and the audiobook rows from the same result.
        A metadata or hint store failure only removes the extra links - the library still loads.
        """
        import audio_match
        import book_meta
        try:
            saved = book_meta.all()
        except Exception:  # noqa: BLE001 - decoration, never bring the library down
            saved = {}
        try:
            wanted = audio_match._load_hints()
        except Exception:  # noqa: BLE001
            wanted = {}
        by_book: dict[str, list[tuple[str, Path, str, int]]] = {}
        by_audio: dict[str, tuple[str, str]] = {}
        for root in self.dirs.get("books", []):
            index = (self._audio_idx.get(root) or (0, {}))[1]
            if not index:
                continue
            for bid, entries in audio_match.pair(rows, index, saved, wanted).items():
                target = by_book.setdefault(bid, [])
                for label, path, ext, size in entries:
                    if any(e[1] == path for e in target):
                        continue
                    target.append((label, path, ext, size))
                    by_audio.setdefault(str(path.resolve()), (bid, label))
        # 2026-11-26: once a chapter set has been joined, the e-book gets ONE audiobook - the joined
        # file - instead of a "version" for every original track. The part rows are left alone so a
        # still-cached `/v1/audiobooks` list keeps playing until it refreshes.
        joins = self._joined_replacements()
        if joins:
            claimed: set[Path] = set()
            for bid, entries in by_book.items():
                merged: list[tuple[str, Path, str, int]] = []
                for label, path, ext, size in entries:
                    try:
                        joined = joins.get(str(path.resolve()))
                    except OSError:
                        joined = None
                    if joined is None:
                        merged.append((label, path, ext, size))
                        continue
                    jp, jext, jsize = joined
                    if jp in claimed:
                        continue
                    claimed.add(jp)
                    merged.append(("", jp, jext, jsize))
                    by_audio.setdefault(str(jp.resolve()), (bid, ""))
                by_book[bid] = merged
        for bid, label, path, ext, size in self._consolidated_links():
            linked = by_book.setdefault(bid, [])
            if bid in paths and not any(e[0] == label for e in linked):
                linked.append((label, path, ext, size))
                by_audio.setdefault(str(path.resolve()), (bid, label))
        self._fuzzy, self._fuzzy_audio = by_book, by_audio
        for root in self.dirs.get("books", []):
            index = (self._audio_idx.get(root) or (0, {}))[1]
            if not index and not by_book:
                continue
            near = self._keys_by_book(index)
            for row in rows:
                bid = str(row.get("id") or "")
                path = paths[bid]
                if root not in path.parents:
                    continue
                audio = self._pick_audio(path, index)
                variants = self._audio_variants(path, index, near)
                if audio:
                    row["audio_ext"], row["audio_size"] = audio[1], audio[2]
                if variants:
                    # every audiobook of this book: "" = same name; "AI narration" = "<name> - AI narration.m4b"
                    row["audio_variants"] = [{"key": k, "label": k or "Audiobook", "size": e[2], "ext": e[1]}
                                             for k, e in variants]
                    if not audio:  # only a "- something" version exists: that one is the book's audio
                        row["audio_ext"], row["audio_size"] = variants[0][1][1], variants[0][1][2]
                if row.get("audio_size"):
                    continue
                linked = by_book.get(bid) or []
                if not linked:
                    continue
                row["audio_ext"], row["audio_size"] = linked[0][2], linked[0][3]
                row["audio_variants"] = [{"key": label, "label": label or "Audiobook", "size": size, "ext": ext}
                                         for label, _, ext, size in linked]

    def _consolidated_links(self) -> list[tuple[str, str, Path, str, int]]:
        """(book id, label, file, ext, size) for joined audiobooks whose parts were cleaned up: with the parts gone
        there is no name left in the books folder to match, but the link was saved with the joined file."""
        if self.join_dir is None:
            return []
        import audio_join
        return [(str(item["book"]), str(item.get("variant") or ""), f, str(item.get("ext") or "mp3"), item["size"])
                for root in self.dirs.get("books", []) for item, f in audio_join.consolidated(self.join_dir, root) if item.get("book")]

    def _index_audio(self, root: Path, fresh: bool = False) -> dict[str, list[tuple[Path, str, int]]]:
        """Every audio file under one books folder, by `_stem_key` -> [(path, ext, size)]. Kept for
        a minute (`fresh=False`), since a book's audio is read in many pieces, one lookup each."""
        with self._lock:
            hit = self._audio_idx.get(root)
            if hit and not fresh and time.time() - hit[0] < SCAN_EVERY:
                return hit[1]
        index: dict[str, list[tuple[Path, str, int]]] = {}
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith((".", "$")))
            for fn in sorted(filenames):
                stem, _, ext = fn.rpartition(".")
                if not stem or fn.startswith(".") or ext.lower() not in KINDS["music"]:
                    continue
                f = Path(dirpath) / fn
                try:
                    index.setdefault(self._stem_key(fn), []).append((f, ext.lower(), f.stat().st_size))
                except OSError:
                    continue
        with self._lock:
            self._audio_idx[root] = (time.time(), index)
        return index

    @staticmethod
    def _pick_audio(book: Path, index: dict[str, list[tuple[Path, str, int]]]) -> tuple[Path, str, int] | None:
        """The audio file that belongs to this book: the same name next to it; failing that, in a
        folder below it (owner's own layout, 2026-11-11: the .epub files with an "audiobook" folder
        beside them); failing that, anywhere in the same books folder (an "ebooks" and an "audio"
        folder side by side). Always the exact same name, so nothing is paired by guesswork."""
        found = index.get(Library._stem_key(book.name))
        if not found:
            return None
        here = book.parent

        def rank(entry: tuple[Path, str, int]) -> tuple[int, int, str]:
            folder = entry[0].parent
            if folder == here:
                return (0, 0, entry[0].name)
            if here in folder.parents:
                return (1, len(folder.parts), entry[0].as_posix())
            return (2, len(folder.parts), entry[0].as_posix())
        return min(found, key=rank)

    @staticmethod
    def _keys_by_book(index: dict[str, list[tuple[Path, str, int]]]) -> dict[str, list[str]]:
        """Book key -> the audio keys that are that name, or that name plus "-something" (for `_audio_variants`)."""
        near: dict[str, list[str]] = {}
        for akey in index:
            for i, ch in enumerate(akey):
                if ch == "-":
                    near.setdefault(akey[:i], []).append(akey)
            near.setdefault(akey, []).append(akey)
        return near

    @staticmethod
    def _audio_variants(book: Path, index: dict[str, list[tuple[Path, str, int]]],
                        near: dict[str, list[str]] | None = None) -> list[tuple[str, tuple[Path, str, int]]]:
        """The book's audiobooks: the same-name one (key "") and any "<same name> - <label>" one (owner, 2026-11-16:
        an AI narration made next to the bought audiobook; the reader lets you pick). Closest folder wins per key.
        `near` (`_keys_by_book`) saves going through every audio file when many books are looked up."""
        bkey = Library._stem_key(book.name)
        here = book.parent
        out: dict[str, tuple[Path, str, int]] = {}
        for akey in index if near is None else near.get(bkey, ()):
            entries = index[akey]
            if akey == bkey:
                label = ""
            elif akey.startswith(bkey + "-"):
                stem = entries[0][0].name.rpartition(".")[0]
                label = stem.split(" - ", 1)[1].strip() if " - " in stem else stem[len(book.name.rpartition(".")[0]):].strip(" -")
            else:
                continue
            best = min(entries, key=lambda e: (0 if e[0].parent == here else 1 if here in e[0].parent.parents else 2, len(e[0].parts)))
            if label not in out:
                out[label] = best
        return sorted(out.items(), key=lambda kv: (kv[0] != "", kv[0].casefold()))

    def audio_for(self, path: Path, variant: str | None = None) -> Path | None:
        """A book's own audiobook file - same name, any audio extension; see `_pick_audio`. With `variant`, the
        "<name> - <variant>" one instead (see `_audio_variants`). Falls back to a title match from
        `_link_audiobooks` so a downloaded release with a different name still plays from the book."""
        if variant:
            for root in self.dirs.get("books", []):
                try:
                    inside = root == path.parent or root in path.parents or root.resolve() in path.resolve().parents
                except OSError:
                    inside = False
                if inside:
                    for k, e in self._audio_variants(path, self._index_audio(root)):
                        if k.casefold() == variant.casefold() and e[0].is_file():
                            return e[0]
        else:
            for ext in KINDS["music"]:      # the common case, with no walk at all
                a = path.with_suffix("." + ext)
                if a.is_file():
                    return a
            for root in self.dirs.get("books", []):
                try:
                    inside = root == path.parent or root in path.parents or root.resolve() in path.resolve().parents
                except OSError:
                    inside = False
                if inside:
                    idx = self._index_audio(root)
                    hit = self._pick_audio(path, idx)
                    if hit and hit[0].is_file():
                        return hit[0]
                    v = self._audio_variants(path, idx)
                    if v and v[0][1][0].is_file():
                        return v[0][1][0]
        linked = self._fuzzy.get(self._book_id(path)) or []
        for label, audio, _ext, _size in linked:
            if variant is not None and (label or "").casefold() != variant.casefold():
                continue
            if audio.is_file():
                return audio
        return None

    def audiobooks(self, force: bool = False) -> list[dict[str, Any]]:
        """Every audio file inside the books folders (owner request, 2026-11-11: "make sure i can
        dowload some audiobooks to the watch"): a book's own audiobook (same stem as the book) and
        ones with no ebook at all (a bare .m4b). For a device that only plays - it gets its own ids,
        so a file with no book next to it is reachable too. Cached like `scan`; never holds a path."""
        with self._lock:
            hit = self._cache.get(AUDIOBOOKS)
            if hit and not force and time.time() - hit[0] < SCAN_EVERY:
                return hit[1]
        self.scan("books", bool(force))   # populates the title-match links used below
        out: list[dict[str, Any]] = []
        paths: dict[str, Path] = {}
        for root in self.dirs.get("books", []):
            if not root.is_dir():
                continue
            book_keys: set[str] = set()
            found: list[dict[str, Any]] = []
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith((".", "$")))
                base = Path(dirpath)
                for fn in sorted(filenames):
                    stem, _, ext = fn.rpartition(".")
                    if not stem or fn.startswith("."):
                        continue
                    if ext.lower() in KINDS["books"]:
                        book_keys.add(self._stem_key(fn))
                    if ext.lower() not in KINDS["music"] or len(out) + len(found) >= MAX_ITEMS:
                        continue
                    f = base / fn
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    rel = f.relative_to(root).as_posix()
                    aid = self.make_id(root, rel)
                    paths[aid] = f
                    found.append({"id": aid, "title": stem, "ext": ext.lower(), "size": st.st_size, "mtime": int(st.st_mtime),
                                  "folder": rel.rsplit("/", 1)[0] if "/" in rel else "", "_key": self._stem_key(fn)})
            for item in found:
                stem_key = item.pop("_key")
                owner = self._fuzzy_audio.get(str(paths[item["id"]].resolve()))
                item["has_book"] = stem_key in book_keys or owner is not None
                if owner:
                    item["book"], item["variant"] = owner
            if self.join_dir is not None:   # 2026-11-23: chapter files -> one audiobook; cut-off downloads marked
                import audio_join
                for item in found:
                    if audio_join.broken(paths[item["id"]]):
                        item["broken"] = True
                found = audio_join.group(root, found, paths, self.join_dir, self.make_id, self._audiobooks_changed)
                known = {it["id"] for it in found}
                for item, f in audio_join.consolidated(self.join_dir, root):   # parts cleaned up 2026-11-29
                    if item["id"] not in known:
                        paths[item["id"]] = f
                        found.append(item)
            out.extend(found)
        with self._lock:
            self._cache[AUDIOBOOKS] = (time.time(), out)
            self._paths[AUDIOBOOKS] = paths
            self._generation[AUDIOBOOKS] = self._generation.get(AUDIOBOOKS, 0) + 1
        return out

    def _audiobooks_changed(self) -> None:
        """A background join finished: list it on the next request."""
        with self._lock:
            self._cache.pop(AUDIOBOOKS, None)

    def find_audiobook(self, item_id: str) -> Path | None:
        """The audio file for an id from `audiobooks()` - only while it is still inside a books folder."""
        if not re.fullmatch(r"[0-9a-f]{16}", item_id or ""):
            return None
        f = self._path(AUDIOBOOKS, item_id)   # review C2/INC-01: known id, no list walk per 4 MB piece
        if f is None:
            self.audiobooks()
            f = self._path(AUDIOBOOKS, item_id)
            if f is None and self._retry_missing(AUDIOBOOKS, item_id):
                self.audiobooks(True)   # a just-added file should not 404 until an unrelated throttle expires
                f = self._path(AUDIOBOOKS, item_id)
        if f is None:
            return None
        try:
            real = f.resolve()
        except OSError:
            return None
        if real.is_file() and any(r == real.parent or r in real.parents for r in self.dirs.get("books", [])):
            return real
        if real.is_file() and self.join_dir is not None and real.parent == self.join_dir.resolve():
            return real   # a joined multi-part audiobook (audio_join)
        return None


class Tickets:
    """Short-lived secret URLs for a file, so a <video>/<audio>/<img> tag (which cannot send the
    session header) can stream it. Created only for a signed-in session, valid a few hours."""

    def __init__(self, ttl: float = 6 * 3600) -> None:
        self.ttl = ttl
        self._t: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def issue(self, path: Path, ctype: str, name: str = "", convert: str = "", url: str = "", headers: dict[str, str] | None = None,
              **extra: Any) -> str:
        """`url` (+ `headers`, kept on the server) = stream that address instead of a file (Jellyfin through the agent);
        `path` then only names it, so the tunnel rules can tell what kind it is (a .mkv name = a video)."""
        import secrets
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._t.items() if v["exp"] < now]:
                del self._t[k]
            if len(self._t) > 4000:  # a runaway client: drop the oldest half
                for k in sorted(self._t, key=lambda k: self._t[k]["exp"])[:2000]:
                    del self._t[k]
            tok = secrets.token_urlsafe(18)
            self._t[tok] = {"path": path, "ctype": ctype, "name": name or path.name, "convert": convert, "exp": now + self.ttl,
                            "url": url, "headers": dict(headers or {}), **extra}
        return tok

    def get(self, tok: str) -> dict[str, Any] | None:
        with self._lock:
            v = self._t.get(tok)
            if v and v["exp"] < time.time():
                del self._t[tok]
                return None
            return v


def subtitles_for(path: Path) -> list[tuple[str, Path]]:
    """[(language tag, file)] for "<name>.<lang>.srt|vtt" beside a film."""
    out = []
    try:
        for f in path.parent.iterdir():
            if f.suffix.lower() in (".srt", ".vtt") and f.name.startswith(path.stem + ".") and f.is_file():
                tag = f.name[len(path.stem) + 1:-len(f.suffix)]
                if tag and len(tag) <= 8:
                    out.append((tag, f))
    except OSError:
        pass
    return sorted(out)


def mime_of(path: Path) -> str:
    return MIME.get(path.suffix.lstrip(".").lower(), "application/octet-stream")
