"""library.py: sync keys, duplicate check, chunked upload (resume / retry / gap), index, thumbnails."""

import os
import tempfile
from pathlib import Path

from library import Library, SyncKeys, kind_of, missing, write_chunk


def tmp() -> Path:
    return Path(tempfile.mkdtemp())


def test_sync_keys_bind_resolve_rebind_revoke():
    d = tmp()
    ks = SyncKeys(d / "k.json")
    k1 = ks.bind("ana", "phone-1", "Phone")
    assert ks.resolve(k1) == "ana"
    assert ks.resolve("sk_nope") is None and ks.resolve("not-a-key") is None
    k2 = ks.bind("ana", "phone-1", "Phone")          # re-bind replaces the old key
    assert ks.resolve(k1) is None and ks.resolve(k2) == "ana"
    assert SyncKeys(d / "k.json").resolve(k2) == "ana"  # persisted (hashed)
    assert k2 not in (d / "k.json").read_text()      # the raw key is never stored
    kid = ks.list("ana")[0]["id"]
    assert ks.revoke(kid) and ks.resolve(k2) is None
    assert not ks.revoke("short")


def test_missing():
    d = tmp()
    (d / "a.jpg").write_bytes(b"12345")
    (d / "b.jpg").write_bytes(b"1")
    m = missing(lambda r: d / r, [{"p": "a.jpg", "size": 5}, {"p": "b.jpg", "size": 9}, {"p": "c.jpg", "size": 1}])
    assert m == ["b.jpg", "c.jpg"]


def test_chunks_assemble_resume_and_retry():
    d = tmp()
    dst = d / "Phone" / "Camera" / "IMG_1.jpg"
    data = os.urandom(10_000)
    assert write_chunk(dst, 0, data[:4000], len(data)) == {"done": False, "have": 4000}
    assert not dst.exists()                                         # never a half file in place
    assert write_chunk(dst, 8000, data[8000:], len(data)) == {"done": False, "have": 4000}  # gap -> resume hint
    assert write_chunk(dst, 0, data[:4000], len(data))["have"] == 4000  # retried chunk is fine
    assert write_chunk(dst, 4000, data[4000:8000], len(data))["have"] == 8000
    r = write_chunk(dst, 8000, data[8000:], len(data), mtime=1_700_000_000)
    assert r == {"done": True, "have": 10_000}
    assert dst.read_bytes() == data and int(dst.stat().st_mtime) == 1_700_000_000
    assert not dst.with_name(dst.name + ".part").exists()


def test_chunk_validation():
    d = tmp()
    for off, total in ((-1, 10), (5, 3)):
        try:
            write_chunk(d / "x", off, b"1234", total)
            raise AssertionError("should refuse")
        except ValueError:
            pass


def test_index_newest_first_and_kinds():
    d = tmp()
    for i, n in enumerate(["Camera/a.jpg", "Camera/b.mp4", "Docs/c.pdf", ".trash/d.jpg", "Camera/e.jpg.part"]):
        f = d / n
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
        os.utime(f, (1000 + i, 1000 + i))
    lib = Library(d / "thumbs")
    assert [i["p"] for i in lib.index(d)] == ["Camera/b.mp4", "Camera/a.jpg"]
    assert [i["p"] for i in lib.index(d, "image")] == ["Camera/a.jpg"]
    assert kind_of("X.HEIC") == "image" and kind_of("v.MOV") == "video" and kind_of("a.pdf") == "file"


def test_thumbnail_if_pillow():
    try:
        from PIL import Image
    except ImportError:
        print("      (Pillow missing - thumbnail test skipped)")
        return
    d = tmp()
    src = d / "big.png"
    Image.new("RGB", (2000, 1000), (200, 50, 50)).save(src)
    lib = Library(d / "thumbs")
    jpg = lib.thumbnail(src, 256)
    assert jpg[:2] == b"\xff\xd8"
    from io import BytesIO
    assert max(Image.open(BytesIO(jpg)).size) == 256
    assert lib.thumbnail(src, 256) == jpg and len(list((d / "thumbs").iterdir())) == 1  # cached


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} library tests passed")
