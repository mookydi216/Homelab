"""python test_manga_care.py - nothing here touches the real library."""
import io, os, tempfile, zipfile
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
import manga_care as c


def page(w=900, h=1300, m=0, fmt="JPEG", bg="white", seed=1):
    im = Image.new("RGB", (w, h), bg); rng = np.random.default_rng(seed)
    art = Image.fromarray(np.kron(rng.integers(0, 255, ((h - 2 * m) // 20 + 1, (w - 2 * m) // 20 + 1), np.uint8), np.ones((20, 20), np.uint8)))
    im.paste(art.crop((0, 0, w - 2 * m, h - 2 * m)).convert("RGB"), (m, m)); ImageDraw.Draw(im).rectangle((m, m, w - m - 1, h - m - 1), outline="gray", width=6)
    b = io.BytesIO(); im.save(b, fmt, **({"quality": 97} if fmt == "JPEG" else {})); return b.getvalue()


def book(d, pages, name="Ch 1 - A.cbz"):
    p = Path(d, name)
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("ComicInfo.xml", "<ComicInfo><LanguageISO>en</LanguageISO></ComicInfo>")
        for i, b in enumerate(pages, 1): z.writestr(f"{i:04d}.jpg", b)
    return p


def test_shrinks_and_keeps_everything():
    with tempfile.TemporaryDirectory() as d:
        p = book(d, [page(m=120), page(seed=2), page(fmt="PNG", seed=3)]); os.utime(p, (1e9, 1e9)); old = p.stat().st_size
        r = c.pack(p); assert r["state"] == "small" and p.stat().st_size == r["new"] < old * .9, r
        with zipfile.ZipFile(p) as z:
            assert z.namelist() == ["ComicInfo.xml", "0001.webp", "0002.webp", "0003.webp"] and b"LanguageISO" in z.read("ComicInfo.xml")
            sizes = [Image.open(io.BytesIO(z.read(n))).size for n in z.namelist()[1:]]
        assert sizes[1:] == [(900, 1300)] * 2 and 660 <= sizes[0][0] <= 690        # 120 px margins cut, the rest untouched
        assert int(p.stat().st_mtime) == int(1e9) and c.pack(p)["state"] == "done" and os.listdir(d) == [p.name]


def test_damaged_chapters_are_found_and_left_alone():
    with tempfile.TemporaryDirectory() as d:
        b = page(); p = book(d, [b, b[:len(b) // 2]]); raw = p.read_bytes()
        r = c.pack(p); assert r["state"] == "bad" and r["bad"][0].startswith("0002.jpg") and p.read_bytes() == raw
        e = Path(d, "Ch 2.cbz"); e.write_bytes(b""); assert c.pack(e)["state"] == "bad"
        t = Path(d, "Ch 3.cbz"); t.write_bytes(raw[:-4000]); assert c.pack(t)["state"] == "bad" and t.read_bytes() == raw[:-4000]


def test_margins():
    im = lambda **k: Image.open(io.BytesIO(page(**k)))  # noqa: E731
    assert c.margins(im()) is None and c.margins(Image.new("RGB", (900, 1300), "white")) is None
    x0, y0, x1, y1 = c.margins(im(m=100, bg="black")); assert 80 <= x0 <= 100 and 80 <= y0 <= 100 and 800 <= x1 <= 820
    strip = c.margins(im(w=800, h=4000, m=100)); assert strip[1] == 0 and strip[3] == 4000 and strip[0] > 0     # a strip goes on in the next page
    assert c.margins(im(m=300)) is None                                                                          # mostly empty on purpose


def test_small_formats_are_not_saved_again():
    b = page(fmt="WEBP"); assert c._page(b) == (b, None)
    assert c._page(page(w=100, h=17000, fmt="PNG"))[1] is None


def test_words():
    assert c.ranges(["3", "1", "2", "7.5", "9"]) == "1-3, 7.5, 9"
    assert "stand-in" in c.plain("the source gave a placeholder image instead of chapter 3's pages") and "did not answer" in c.plain("<urlopen error timed out>")
    assert c.plain("weird").endswith("weird")


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"): f(); print("ok", n)
