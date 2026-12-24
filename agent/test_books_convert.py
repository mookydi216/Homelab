"""books_convert.py: which formats need converting, page order, and the cache. Run: python test_books_convert.py"""
import tempfile
import zipfile
from pathlib import Path

import books_convert as bc


def test_target_ext():
    assert bc.target_ext(Path("a.DJVU")) == ".pdf" and bc.target_ext(Path("a.cbr")) == ".cbz"
    assert bc.target_ext(Path("a.epub")) is None and bc.target_ext(Path("a.cbz")) is None


def test_page_order_and_images_only():
    d = Path(tempfile.mkdtemp())
    src = d / "x.zip"
    with zipfile.ZipFile(src, "w") as z:
        for n in ("p10.jpg", "p2.jpg", "p1.jpg", "readme.txt"):
            z.writestr(n, n)
    dst = d / "out.cbz"
    if bc.to_cbz(src, dst):  # needs bsdtar/tar able to read zip; skipped where no extractor exists
        names = zipfile.ZipFile(dst).namelist()
        assert len(names) == 3 and all(n.endswith(".jpg") for n in names)
        assert [zipfile.ZipFile(dst).read(n) for n in names] == [b"p1.jpg", b"p2.jpg", b"p10.jpg"]


def test_no_tool_gives_none():
    d = Path(tempfile.mkdtemp())
    (d / "b.djvu").write_bytes(b"x")
    if not bc.shutil.which("ddjvu"):
        assert bc.convert(d / "b.djvu", d / "cache") is None


def test_other_formats_become_epub():
    d = Path(tempfile.mkdtemp())
    (d / "n.md").write_text("# Title\n\nSome **bold** text.\n\n- one\n", encoding="utf-8")
    with zipfile.ZipFile(d / "w.docx", "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                   '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Chap</w:t></w:r></w:p>'
                   '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Hi</w:t></w:r></w:p></w:body></w:document>')
    (d / "r.rtf").write_text(r"{\rtf1\ansi Hello \b world\b0\par Second \'e9}", encoding="latin-1")
    for name, want in (("n.md", "<b>bold</b>"), ("w.docx", "<h1"), ("r.rtf", "Hello")):
        src = d / name
        assert bc.target_ext(src) == ".epub"
        out = bc.builtin_epub(src, d / (name + ".epub"))
        assert out
        z = zipfile.ZipFile(d / (name + ".epub"))
        assert z.namelist()[0] == "mimetype" and want in z.read("OEBPS/book.xhtml").decode()
    assert bc.target_ext(Path("a.mobi")) is None and bc.target_ext(Path("a.azw3"), True) == ".epub"


def test_covers():
    import book_covers as bk
    from PIL import Image
    import io
    d = Path(tempfile.mkdtemp())
    buf = io.BytesIO(); Image.new("RGB", (40, 60), "red").save(buf, "PNG")
    with zipfile.ZipFile(d / "a.epub", "w") as z:
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/c.opf"/></rootfiles></container>')
        z.writestr("OEBPS/c.opf", '<package xmlns="http://www.idpf.org/2007/opf"><metadata><meta name="cover" content="ci"/></metadata><manifest><item id="ci" href="img/c%20x.png" media-type="image/png"/></manifest></package>')
        z.writestr("OEBPS/img/c x.png", buf.getvalue())
    j = bk.cover_jpeg(d / "a.epub")
    assert j and j[:2] == b"\xff\xd8"
    with zipfile.ZipFile(d / "c.cbz", "w") as z:
        z.writestr("2.png", b"x"); z.writestr("1.png", buf.getvalue())
    assert bk.cover_jpeg(d / "c.cbz")
    (d / "z.pdf").write_bytes(b"%PDF")
    assert bk.cover_jpeg(d / "z.pdf") is None


def test_first_page_covers():
    import book_covers as bk
    d = Path(tempfile.mkdtemp())
    (d / "n.md").write_text("# Heading\n\nA paragraph of text for the first page of this document.", encoding="utf-8")
    assert bk.cover_jpeg(d / "n.md")
    (d / "t.txt").write_text("hello world " * 50, encoding="utf-8")
    assert bk.cover_jpeg(d / "t.txt")
    from PIL import Image
    Image.new("RGB", (200, 300), "white").save(d / "x.pdf", "PDF")
    assert bk.cover_jpeg(d / "x.pdf")
