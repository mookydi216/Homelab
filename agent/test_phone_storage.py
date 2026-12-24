"""phone_storage summary + manga relay safety (2026-12-13)."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
tmp = Path(tempfile.mkdtemp())
os.environ["HOMELAB_PHONE_STORAGE"] = str(tmp / "phones")
os.environ["HOMELAB_PHONE_RELAY"] = str(tmp / "relay.json")
import phone_storage  # noqa: E402


def test_summary():
    out = phone_storage.save("abc123", "S24 Ultra", 100, 500, [
        {"kind": "jf", "id": "1", "title": "Wistoria · S01E01", "size": 10},
        {"kind": "jf", "id": "2", "title": "Wistoria · S01E02", "size": 15},
        {"kind": "manga", "id": "m1", "title": "Ch 3", "series": "Giji Harem", "size": 5},
        "junk"])
    assert out["counts"] == {"episodes": 2, "chapters": 1}
    assert out["used_by_homelab"] == 30
    assert {(g["kind"], g["title"], g["n"]) for g in out["series"]} == {("episodes", "Wistoria", 2), ("chapters", "Giji Harem", 1)}
    assert phone_storage.held_titles() == {"wistoria", "giji harem"}
    assert len(phone_storage.all_devices()) == 1


def test_manga_relay():
    import manga
    root = tmp / "Manga"
    (root / "Giji Harem").mkdir(parents=True)
    cbz = root / "Giji Harem" / "Giji Harem - Ch 65.cbz"
    cbz.write_bytes(b"x" * 321)
    manga.directory = lambda: root            # test folder, never the real library
    manga._save = lambda: None                # never write the real manga.json
    manga._st["following"] = {"mid1": {"title": "Giji Harem", "chapters": []}}
    manga.invalidate_disk_cache()
    row = manga.disk_chapters("Giji Harem")[0]

    def refused(fn):
        try:
            fn()
        except manga.MangaError as e:
            return str(e)
        raise AssertionError("expected a refusal")

    assert "relay is off" in refused(lambda: manga.relay_done("mid1", row["iid"], 321))
    manga.set_relay("mid1", True)
    assert "not complete" in refused(lambda: manga.relay_done("mid1", row["iid"], 320))
    assert cbz.exists()
    out = manga.relay_done("mid1", row["iid"], 321)
    assert out["ok"] and not cbz.exists()
    assert row["chapter"] in manga.phone_nums(manga._st["following"]["mid1"])
    assert manga.relay_series()[0]["on_phone"] == 1


def test_all_manga_switch():
    import manga
    root = tmp / "Manga2"
    (root / "Other").mkdir(parents=True)
    cbz = root / "Other" / "Other - Ch 2.cbz"
    cbz.write_bytes(b"y" * 50)
    manga.directory = lambda: root
    manga._save = lambda: None
    manga._st["following"] = {"mid2": {"title": "Other", "chapters": []}}
    manga.invalidate_disk_cache()
    row = manga.disk_chapters("Other")[0]
    try:
        manga.relay_done("mid2", row["iid"], 50)
        raise AssertionError("expected a refusal while the switch is off")
    except manga.MangaError:
        pass
    assert phone_storage.set_relay_settings(manga=True) == {"anime": False, "manga": True}
    assert [r["mid"] for r in manga.relay_series()] == ["mid2"]
    assert manga.relay_done("mid2", row["iid"], 50)["ok"] and not cbz.exists()
    phone_storage.set_relay_settings(manga=False)


if __name__ == "__main__":
    test_summary()
    test_manga_relay()
    test_all_manga_switch()
    print("test_phone_storage: 3 passed")


def test_phone_held_manga_counts_chapters_by_id_and_series(tmp_path, monkeypatch):
    import importlib
    monkeypatch.setenv("HOMELAB_PHONE_STORAGE", str(tmp_path))
    import phone_storage
    importlib.reload(phone_storage)
    phone_storage.save("dev1", "Phone", 1, 2, [
        {"kind": "manga", "id": "iid-a", "title": "Ch 12 · Title", "series": "Witch Hat Atelier", "size": 5},
        {"kind": "manga", "id": "iid-b", "title": "Ch 3", "series": "", "size": 5}])
    ids, by = phone_storage.held_manga()
    assert ids == {"iid-a", "iid-b"}
    assert by == {"witch hat atelier": {"12"}}
    assert phone_storage.chapter_num("Ch 43.6 - Special.cbz") == "43.6"
