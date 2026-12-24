"""Tests for audiobook_cleanup + audio_join consolidation - run: pytest -q test_audiobook_cleanup.py"""
from __future__ import annotations

import json
import os
from pathlib import Path

import audio_join
import audiobook_cleanup as ac


class FakeReclaim:
    def __init__(self, torrents, files, dl):
        self.torrents, self.files, self.dl, self.deleted = torrents, files, dl, []

    def host(self, p):
        return Path(str(p).replace("/downloads/", str(self.dl) + "/"))

    def _qb(self):
        def get(path):
            if path.startswith("/api/v2/torrents/info"):
                return self.torrents
            return self.files[path.split("hash=")[1]]

        def post(path, data):
            self.deleted.append(data["hashes"])
            return 200
        return get, post


class FakeLibrary:
    def __init__(self, root, join_dir, listing):
        self.dirs = {"books": [root]}
        self.join_dir = join_dir
        self.listing = listing
        self.invalidated = False

    def audiobooks(self, force=False):
        return self.listing

    def invalidate(self, kind=None):
        self.invalidated = True


def _setup(tmp_path, extra_audio_in_torrent=False):
    root, dl, jd = tmp_path / "Books", tmp_path / "dl", tmp_path / "joined"
    for d in (root / "Rama", dl / "Rama", jd):
        d.mkdir(parents=True)
    parts = []
    for i in range(1, 4):
        t = dl / "Rama" / f"Rama {i:02d}.mp3"
        t.write_bytes(b"a" * 1000)
        b = root / "Rama" / t.name
        os.link(t, b)            # the download_sorter hard link
        parts.append(b)
    if extra_audio_in_torrent:
        (dl / "Rama" / "Other book.mp3").write_bytes(b"o" * 10)
    gid = "abcdef0123456789"
    (jd / f"{gid}.mp3").write_bytes(b"j" * 3000)
    (jd / f"{gid}.json").write_text(json.dumps({"sig": audio_join._sig(parts), "title": "Rama", "parts": [str(p) for p in parts]}))
    names = [{"name": f"Rama/Rama {i:02d}.mp3"} for i in range(1, 4)] + ([{"name": "Rama/Other book.mp3"}] if extra_audio_in_torrent else [])
    rec = FakeReclaim([{"hash": "h1", "name": "Rama", "progress": 1, "save_path": "/downloads/"}], {"h1": names}, dl)
    lib = FakeLibrary(root, jd, [{"id": gid, "title": "Rama", "ext": "mp3", "folder": "Rama", "parts": 3, "has_book": True}])
    c = ac.AudiobookCleanup(lib, rec, tmp_path / "log.json", duration=lambda p: 300.0 if p.parent == jd else 100.0)
    return c, parts, rec, lib, jd, gid, root


def test_cleanup_keeps_the_joined_book_and_removes_parts_and_torrent(tmp_path):
    c, parts, rec, lib, jd, gid, root = _setup(tmp_path)
    plan = c.run(dry=True)
    assert len(plan["books"]) == 1 and all(p.exists() for p in parts) and rec.deleted == []
    out = c.run(dry=False)
    assert len(out["books"]) == 1 and rec.deleted == ["h1"] and not any(p.exists() for p in parts)
    listed = audio_join.consolidated(jd, root)
    assert listed and listed[0][0]["id"] == gid and listed[0][0]["has_book"] is True
    assert lib.invalidated


def test_torrent_with_other_audio_is_left_alone(tmp_path):
    c, parts, rec, lib, jd, gid, root = _setup(tmp_path, extra_audio_in_torrent=True)
    out = c.run(dry=False)
    assert out["books"] == [] and "other audio" in out["skipped"][0]["why"]
    assert all(p.exists() for p in parts) and rec.deleted == []


def test_short_joined_file_is_not_trusted(tmp_path):
    c, parts, rec, lib, jd, gid, root = _setup(tmp_path)
    c._duration = lambda p: 100.0          # joined 100 s vs parts 300 s
    out = c.run(dry=False)
    assert out["books"] == [] and "shorter" in out["skipped"][0]["why"] and all(p.exists() for p in parts)


def test_consolidated_group_is_never_rejoined(tmp_path):
    c, parts, rec, lib, jd, gid, root = _setup(tmp_path)
    audio_join.mark_consolidated(jd, gid, root, lib.listing[0])
    found = [{"id": f"p{i}", "title": p.stem, "ext": "mp3"} for i, p in enumerate(parts[:2])]
    paths = {f"p{i}": p for i, p in enumerate(parts[:2])}
    queued = []
    audio_join._enqueue, real = (lambda *a: queued.append(a)), audio_join._enqueue
    try:
        audio_join.group(root, found, paths, jd, lambda r, rel: gid, lambda: None)
    finally:
        audio_join._enqueue = real
    assert queued == []


def test_series_pack_torrent_goes_when_every_book_in_it_is_joined(tmp_path):
    c, parts, rec, lib, jd, gid, root = _setup(tmp_path)
    # second book in the SAME torrent
    dl = tmp_path / "dl"
    (root / "Rama2").mkdir(); (dl / "Rama" / "Two").mkdir()
    p2 = []
    for i in range(1, 3):
        t = dl / "Rama" / "Two" / f"Two {i:02d}.mp3"
        t.write_bytes(b"b" * 500)
        b = root / "Rama2" / t.name
        os.link(t, b)
        p2.append(b)
    gid2 = "1111111111111111"
    (jd / f"{gid2}.mp3").write_bytes(b"k" * 1000)
    (jd / f"{gid2}.json").write_text(json.dumps({"sig": audio_join._sig(p2), "title": "Two", "parts": [str(p) for p in p2]}))
    rec.files["h1"] += [{"name": "Rama/Two/Two 01.mp3"}, {"name": "Rama/Two/Two 02.mp3"}]
    lib.listing.append({"id": gid2, "title": "Two", "ext": "mp3", "folder": "Rama2", "parts": 2})
    c._duration = lambda p: 300.0 if p.parent == jd else 100.0
    out = c.run(dry=False)
    assert len(out["books"]) == 2 and rec.deleted == ["h1"] and not any(p.exists() for p in parts + p2)
