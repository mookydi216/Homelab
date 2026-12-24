"""Duplicate follows and covers (2026-12-18). Offline. Run: python test_manga_dupes.py"""
from __future__ import annotations
import json, os, sys, tempfile, zipfile
from pathlib import Path
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import manga  # noqa: E402
import manga_sources  # noqa: E402

U1, U2 = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"
JPG = b"\xff\xd8\xff" + b"x" * 2000


def fresh(follow):
    t = Path(tempfile.mkdtemp(prefix="homelab-dupes-"))
    (t / "Manga").mkdir()
    real = manga.settings
    manga.directory = lambda: t / "Manga"
    manga.STATE, manga.BOOKS_STATE = t / "manga.json", t / "books-state"
    manga.phone_nums = lambda e: {str(n) for n in e.get("on_phone") or []}
    manga._rescan_after_check = lambda: None
    manga._st.clear(); manga._st.update({"following": follow, "recent": {}})
    manga.invalidate_disk_cache(); manga._COVER_MISS.clear()
    return t


def put(t, title, nums, e=None):
    d = t / "Manga" / title; d.mkdir(exist_ok=True)
    for n in nums:
        name = f"Ch {n} - x.cbz"
        with zipfile.ZipFile(d / name, "w") as z:
            z.writestr("0001.jpg", JPG)
        if e is not None:
            e["files"][f"{title}:{n}"] = {"name": name, "iid": manga._library_iid(f"{title}/{name}")}
            e["chapters"].append(f"{title}:{n}")


def entry(title, **k):
    return {"title": title, "status": "to_read", "chapters": [], "files": {}, **k}


def test_other_name_merges_and_keeps_everything():
    a, b = entry("Mayonaka Heart Tune", status="reading"), entry("Tune In", mdx=U1)
    t = fresh({U1: a, "weebcentral:X": b})
    put(t, "Mayonaka Heart Tune", ["1", "2.5"], a); put(t, "Tune In", ["1", "2", "3"], b)
    old1, old25 = a["files"]["Mayonaka Heart Tune:1"]["iid"], a["files"]["Mayonaka Heart Tune:2.5"]["iid"]
    (t / "books-state/_owner").mkdir(parents=True)
    (t / "books-state/_owner/state.json").write_text(json.dumps({"pos": {old1: {"at": 5}, old25: {"at": 6}}, "marks": {}}))
    assert len(manga.merge_duplicate_follows()) == 1
    f = manga._st["following"]
    assert list(f) == [U1] and f[U1]["title"] == "Tune In" and f[U1]["status"] == "reading"
    assert {"Mayonaka Heart Tune", "weebcentral:X"} <= set(f[U1]["aka"]) and f[U1]["weebcentral_source"] == "weebcentral:X"
    assert sorted(p.name[:6].strip(" -") for p in (t / "Manga/Tune In").glob("*.cbz")) == ["Ch 1", "Ch 2", "Ch 2.5", "Ch 3"]
    assert not (t / "Manga/Mayonaka Heart Tune").exists()
    assert (t / "manga-duplicates/Mayonaka Heart Tune/Ch 1 - x.cbz").is_file()      # set aside, not deleted
    pos = json.loads((t / "books-state/_owner/state.json").read_text())["pos"]
    for n, at in (("1", 5), ("2.5", 6)):
        assert pos[manga._library_iid(f"Tune In/Ch {n} - x.cbz")]["at"] == at
    assert manga.merge_duplicate_follows() == []


def test_spelling_and_shared_folder():
    t = fresh({
        "mangatown:k": entry("Koi ka Mahou!", on_phone=["1", "2"]), "mangahere:k": entry("koi_ka_mahou", on_phone=["1"]),
        "mangapill:1": entry("Momose Akira"), "mangakatana:1": entry("Momose Akira")})
    put(t, "Momose Akira", ["1", "2"], manga._st["following"]["mangakatana:1"])
    manga.merge_duplicate_follows()
    assert sorted(manga._st["following"]) == ["mangakatana:1", "mangatown:k"]
    assert len(list((t / "Manga/Momose Akira").glob("*.cbz"))) == 2 and not (t / "manga-duplicates").exists()


def test_different_books_stay_apart():
    t = fresh({U1: entry("Oshimai"), U2: entry("Oshimai", names=["Oshimai"]), "mangapill:1": entry("Oshimai Anthology", mdx="other")})
    assert manga.merge_duplicate_follows() == [] and len(manga._st["following"]) == 3


def test_follow_opens_the_one_already_here():
    fresh({U1: entry("Mayonaka Heart Tune", mdx=U1, names=["Tune In to the Midnight Heart"])})
    assert manga.follow("weebcentral:Z", "Tune In to the Midnight Heart")["id"] == U1 and len(manga._st["following"]) == 1


def test_cover_is_never_a_chapter_page_for_a_followed_series():
    e = entry("S", cover="https://temp.compsci88.com/a.jpg")
    t = fresh({"weebcentral:Q": e}); put(t, "S", ["1"], e); put(t, "Loose", ["1"])
    manga._get = lambda *a, **k: (_ for _ in ()).throw(manga.MangaError("down"))
    manga_sources.cover_bytes = lambda mid: None
    manga_sources.cover_from = lambda url, mid: None
    assert manga.cover_bytes("weebcentral:Q") is None
    manga._COVER_MISS.clear()
    manga_sources.cover_from = lambda url, mid: JPG
    assert manga.cover_bytes("weebcentral:Q") == JPG
    manga_sources.cover_from = lambda url, mid: None
    assert manga.cover_bytes("weebcentral:Q") == JPG      # kept after the first time


if __name__ == "__main__":
    ts = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for x in ts:
        x(); print("ok ", x.__name__)
    print(f"{len(ts)}/{len(ts)} manga duplicate tests passed")
