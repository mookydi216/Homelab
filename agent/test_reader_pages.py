"""E-ink reader pages: text out of txt/epub, a printed-book layout, the 4-bit page bitmap, and the /v1/reader routes."""

import asyncio
import json
import zipfile

import reader_pages as rp

TXT = "\n\n".join(["Chapter One"] + [("Call me Ishmael. Some years ago, never mind how long precisely, having little or no money in my purse. " * 6)] * 30)


def make_epub(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", '<package><manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
                   '<item id="c2" href="ch2.xhtml" media-type="application/xhtml+xml"/></manifest>'
                   '<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
        z.writestr("OEBPS/ch1.xhtml", "<html><head><title>x</title><style>p{color:red}</style></head><body><h1>Loomings</h1>"
                   "<p>Call me Ishmael. Some years ago&#8212;never mind how long precisely&#8212;I thought I would sail about.</p>"
                   "<p>&#8220;Speaking of which,&#8221; he said.</p><p>&#8220;Yes,&#8221; she answered.</p></body></html>")
        z.writestr("OEBPS/ch2.xhtml", "<html><body><h2>The Carpet-Bag</h2><p>I stuffed a shirt or two into my old carpet-bag.</p></body></html>")


def test_txt_and_epub_blocks(tmp_path):
    t = tmp_path / "a.txt"
    t.write_text(TXT)
    assert rp.blocks_from_txt(t)[0] == (0, "Chapter One") and len(rp.blocks_from_txt(t)) == 31
    e = tmp_path / "b.epub"
    make_epub(e)
    b = rp.blocks_from_epub(e)
    assert b[0] == (1, "Loomings") and b[1][0] == 0 and "color:red" not in str(b)
    assert (1, "The Carpet-Bag") in b and len(b) == 6
    assert b[2][1].startswith("“Speaking") and b[3][1].startswith("“Yes")   # short lines of speech stay separate paragraphs


def test_layout_is_a_printed_book(tmp_path):
    look = rp.Look(gap=0).clamp()
    book = rp.Book([(1, "Chapter One")] + [(0, "word " * 150)] * 8, look)
    assert len(book.pages) >= 2
    # no paragraph gap (gap=0): consecutive text lines sit exactly one line apart, the paragraph break is just the indent
    ys = [y for y, _ in book.pages[0]]
    steps = {b - a for a, b in zip(ys[3:], ys[4:])}
    assert steps == {book.lh}, steps
    first_lines = [ln for _, ln in book.pages[0] if ln.kind == 0 and ln.x > 0]
    assert first_lines and all(ln.x == int(look.size * 1.4) for ln in first_lines)


def test_page_bitmap_round_trip(tmp_path):
    t = tmp_path / "a.txt"
    t.write_text(TXT)
    look = rp.Look(w=400, h=300, size=18, margin=20, top=16)
    n = rp.page_count(t, "txt", look)
    assert n >= 2
    blob = rp.render_page(t, "txt", 1, look)
    img, page, pages = rp.unpack(blob)
    assert (img.size, page, pages) == ((400, 300), 1, n) and len(blob) == rp.HEADER + 400 * 300 // 2
    dark = sum(1 for p in img.tobytes() if p < 100)
    assert 300 < dark < 400 * 300 * 0.4             # there is text, and it is mostly paper
    assert rp.render_page(t, "txt", 999, look)[8:10] == (n - 1).to_bytes(2, "little")     # past the end = last page
    strip = rp.render_page(t, "txt", 1, look, 100, 40)                                      # 40 rows from row 100, same pixels as the full page
    simg, _, _ = rp.unpack(strip)
    assert simg.size == (400, 40) and simg.tobytes() == img.crop((0, 100, 400, 140)).tobytes()


def test_routes(tmp_path):
    import server_app
    server_app.load_routes()
    import routes_library as rl
    import routes_reader as rr
    from media_library import Library
    (tmp_path / "moby.txt").write_text(TXT)
    make_epub(tmp_path / "loom.epub")
    (tmp_path / "x.mobi").write_bytes(b"nope")
    old, old_dir = rl.library, rl.STATE_DIR
    rl.library = rr.library = Library({"books": [str(tmp_path)]})
    rl.STATE_DIR = tmp_path / "state"

    class Req:
        headers: dict = {}

    try:
        books = asyncio.run(rr.reader_books(Req()))["books"]
        assert {b["ext"] for b in books} == {"txt", "epub"} and all(b["page"] == -1 for b in books)
        iid = next(b["id"] for b in books if b["ext"] == "txt")
        r = asyncio.run(rr.reader_page(Req(), iid, 2, 400, 300, 18, 20, 0))
        assert r.media_type == "application/x-eink-page" and r.body[:4] == b"EP4\x00"
        assert asyncio.run(rr.reader_pos(Req(), {"id": iid, "page": 2, "pages": 9}))["ok"]
        again = next(b for b in asyncio.run(rr.reader_books(Req()))["books"] if b["id"] == iid)
        assert again["page"] == 2 and abs(again["frac"] - 0.25) < 1e-3
        state = json.loads((tmp_path / "state" / "_owner" / "state.json").read_text())
        assert state["pos"][iid]["f"] == 0.25 and "i" not in state["pos"][iid]       # the phone reader then uses the fraction
    finally:
        rl.library = rr.library = old
        rl.STATE_DIR = old_dir
