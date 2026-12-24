"""Tests for torrent_reclaim - run: pytest -q test_torrent_reclaim.py"""
from __future__ import annotations

from pathlib import Path

import torrent_reclaim as tr

BIG = 60 * 1024 * 1024


def _make(tmp: Path, torrents: list[dict], files: dict[str, list[dict]], history: list[dict], probe_ok=True):
    dl, tv = tmp / "dl", tmp / "tv"
    dl.mkdir()
    tv.mkdir()
    posts: list[tuple[str, dict]] = []

    def http(kind: str, path: str, data: dict | None = None):
        if kind == "qb":
            if path.startswith("/api/v2/torrents/info"):
                return torrents
            if path.startswith("/api/v2/torrents/files"):
                return files[path.split("hash=")[1]]
        if kind == "qb-post":
            posts.append((path, data))
            return 200
        if kind == "sonarr":
            return {"records": history, "totalRecords": len(history)}
        if kind == "radarr":
            return {"records": [], "totalRecords": 0}
        raise AssertionError(kind)

    cfg = {"path_map": {"/downloads/": str(dl) + "/", "/tv/": str(tv) + "/"}, "delete_torrent_copy": True}
    integ = {"sonarr": {"url": "x", "api_key": "k"}, "radarr": {"url": "x", "api_key": "k"}}
    r = tr.TorrentReclaim(lambda: integ, tmp / "log.json", cfg, http=http, probe=lambda p: probe_ok)
    return r, dl, tv, posts


def _file(p: Path, size: int = BIG) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("wb") as fh:
        fh.truncate(size)
    return p


def test_fully_imported_torrent_is_removed_with_files(tmp_path):
    r, dl, tv, posts = _make(tmp_path,
                             [{"hash": "h1", "name": "Show S01", "progress": 1, "save_path": "/downloads/"}],
                             {"h1": [{"name": "Show S01/E01.mkv", "size": BIG}, {"name": "Show S01/info.nfo", "size": 100}]},
                             [{"data": {"droppedPath": "/downloads/Show S01/E01.mkv", "importedPath": "/tv/Show/E01.mkv"}}])
    _file(dl / "Show S01" / "E01.mkv")
    _file(tv / "Show" / "E01.mkv")
    out = r.run()
    assert out["ok"] and len(out["removed"]) == 1
    assert posts == [("/api/v2/torrents/delete", {"hashes": "h1", "deleteFiles": "true"})]
    assert r.history()[0]["name"] == "Show S01"


def test_partly_imported_pack_and_incomplete_torrent_are_kept(tmp_path):
    r, dl, tv, posts = _make(tmp_path,
                             [{"hash": "h1", "name": "Pack", "progress": 1, "save_path": "/downloads/"},
                              {"hash": "h2", "name": "Half", "progress": 0.5, "save_path": "/downloads/"}],
                             {"h1": [{"name": "Pack/E01.mkv", "size": BIG}, {"name": "Pack/OVA.mkv", "size": BIG}],
                              "h2": [{"name": "Half/E01.mkv", "size": BIG}]},
                             [{"data": {"droppedPath": "/downloads/Pack/E01.mkv", "importedPath": "/tv/Show/E01.mkv"}},
                              {"data": {"droppedPath": "/downloads/Half/E01.mkv", "importedPath": "/tv/Show/E01.mkv"}}])
    _file(tv / "Show" / "E01.mkv")
    out = r.run()
    assert out["removed"] == [] and posts == []


def test_missing_or_unplayable_library_copy_blocks_removal(tmp_path):
    torrents = [{"hash": "h1", "name": "Show", "progress": 1, "save_path": "/downloads/"}]
    files = {"h1": [{"name": "Show/E01.mkv", "size": BIG}]}
    hist = [{"data": {"droppedPath": "/downloads/Show/E01.mkv", "importedPath": "/tv/Show/E01.mkv"}}]
    r, dl, tv, posts = _make(tmp_path, torrents, files, hist)
    _file(dl / "Show" / "E01.mkv")
    out = r.run()
    assert out["removed"] == [] and "missing" in out["skipped"][0]["why"] and posts == []
    _file(tv / "Show" / "E01.mkv")
    r._probe = lambda p: False
    out = r.run()
    assert out["removed"] == [] and "ffprobe" in out["skipped"][0]["why"]


def test_dry_run_deletes_nothing(tmp_path):
    r, dl, tv, posts = _make(tmp_path,
                             [{"hash": "h1", "name": "Show", "progress": 1, "save_path": "/downloads/"}],
                             {"h1": [{"name": "Show/E01.mkv", "size": BIG}]},
                             [{"data": {"droppedPath": "/downloads/Show/E01.mkv", "importedPath": "/tv/Show/E01.mkv"}}])
    _file(dl / "Show" / "E01.mkv")
    _file(tv / "Show" / "E01.mkv")
    out = r.run(dry=True)
    assert len(out["removed"]) == 1 and posts == [] and r.history() == []
