import time

import photo_index as pi
from library import image_thumb

PIL = __import__("pytest").importorskip("PIL")
from PIL import Image  # noqa: E402


def make_photo(path, when="2024:07:14 20:31:05", gps=None, size=(64, 48)):
    im = Image.new("RGB", size, (200, 100, 50))
    ex = Image.Exif()
    ex.get_ifd(0x8769)[0x9003] = when
    if gps:
        g = ex.get_ifd(0x8825)
        lat, lon = gps
        g[1], g[2] = ("N" if lat >= 0 else "S"), tuple(map(float, (int(abs(lat)), int(abs(lat) % 1 * 60), (abs(lat) * 3600) % 60)))
        g[3], g[4] = ("E" if lon >= 0 else "W"), tuple(map(float, (int(abs(lon)), int(abs(lon) % 1 * 60), (abs(lon) * 3600) % 60)))
    im.save(path, "JPEG", exif=ex)


def test_exif_date_and_gps(tmp_path):
    p = tmp_path / "a.jpg"
    make_photo(p, gps=(38.7223, -9.1393))
    e = pi.exif_info(p)
    assert abs(e["lat"] - 38.7223) < 0.001 and abs(e["lon"] + 9.1393) < 0.001
    assert time.strftime("%Y-%m-%d %H:%M", time.localtime(e["taken"])) == "2024-07-14 20:31" and e["w"] == 64
    assert pi.exif_info(tmp_path / "missing.jpg")["taken"] is None


def build(tmp_path):
    root = tmp_path / "anna"
    root.mkdir()
    make_photo(root / "lisbon.jpg", "2024:07:14 20:31:05", (38.7223, -9.1393))
    make_photo(root / "porto.jpg", "2024:09:02 10:00:00", (41.1579, -8.6291))
    make_photo(root / "nogps.jpg", "2023:01:05 09:00:00")
    other = tmp_path / "bob"
    other.mkdir()
    make_photo(other / "b.jpg", "2024:07:15 08:00:00", (38.7, -9.1))
    ix = pi.Index(tmp_path / "p.db")
    ix.scan([("anna", root), ("bob", other)])
    return ix, root


def ts(s):
    return time.mktime(time.strptime(s, "%Y-%m-%d"))


def test_search_by_date_place_owner(tmp_path):
    ix, root = build(tmp_path)
    assert ix.stats()["photos"] == 4 and ix.stats("anna")["with_place"] == 2
    names = lambda rows: sorted(r["path"].rsplit("/", 1)[-1] for r in rows)  # noqa: E731
    assert names(ix.search("anna", start=ts("2024-07-01"), end=ts("2024-08-01"))) == ["lisbon.jpg"]
    assert names(ix.search("anna", start=ts("2024-01-01"))) == ["lisbon.jpg", "porto.jpg"]
    assert names(ix.search("anna", near=(38.72, -9.14, 20))) == ["lisbon.jpg"]
    assert names(ix.search("anna", box=(40, -9, 42, -8))) == ["porto.jpg"]
    assert names(ix.search(None, near=(38.72, -9.14, 20))) == ["b.jpg", "lisbon.jpg"]
    assert names(ix.search("anna", q="porto")) == ["porto.jpg"]  # file names count too
    assert ix.search("anna", limit=1)[0]["path"].endswith("porto.jpg")  # newest first


def test_rescan_keeps_tags_and_drops_deleted(tmp_path):
    ix, root = build(tmp_path)
    pid = ix.search("anna", q="lisbon")[0]["id"]
    ix.set_tags(pid, ["sunset", "river"])
    assert ix.scan([("anna", root), ("bob", tmp_path / "bob")]) == {"new": 0, "gone": 0}
    assert [r["path"].rsplit("/", 1)[-1] for r in ix.search("anna", q="sunset")] == ["lisbon.jpg"]
    (root / "lisbon.jpg").unlink()
    assert ix.scan([("anna", root), ("bob", tmp_path / "bob")])["gone"] == 1
    nxt = ix.next_untagged()
    assert nxt and not nxt["tags"]


def test_clusters_and_thumb_and_tags_parse(tmp_path):
    ix, root = build(tmp_path)
    far = ix.clusters("anna", 3)
    assert sum(c["n"] for c in far) == 2 and len(far) <= 2
    near = ix.clusters(None, 12)
    assert sum(c["n"] for c in near) == 3 and len(near) == 3 or len(near) == 2
    j = image_thumb(root / "porto.jpg", 32)
    assert j[:2] == b"\xff\xd8"
    assert pi.parse_tags("Here are the keywords: sunset, 2. Beach\n- dog; dog, a very long phrase that is far more than thirty characters") == ["sunset", "beach", "dog"]


def test_an_unplugged_folder_keeps_its_rows(tmp_path):
    ix, root = build(tmp_path)
    make_photo(tmp_path / "anna" / "extra.jpg")
    root.rename(tmp_path / "away")
    assert ix.scan([("anna", root), ("bob", tmp_path / "bob")])["gone"] == 0 and ix.stats("anna")["photos"] == 3
    (tmp_path / "away").rename(root)
    (root / "porto.jpg").unlink()
    assert ix.scan(iter([("anna", root)]))["gone"] == 1
