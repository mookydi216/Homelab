"""Sign and fill PDFs (2026-12-20, owner's pick 13). The phone sends where was written and drawn, as parts of the page (0..1 from the top
left); this puts it into a copy as real lines and text. The original is never changed and stays searchable."""

from __future__ import annotations

import ctypes
import functools
import io
from typing import Any

from reader_pages import PDF_LOCK

MAX = 100 << 20
DARK = (20, 30, 80)


def _alone(fn: Any) -> Any:  # noqa: ANN401
    """pdfium is not thread-safe: two PDFs at once (the phone loads several pages together) can crash the whole server."""
    @functools.wraps(fn)
    def locked(*a: Any, **k: Any) -> Any:  # noqa: ANN401
        with PDF_LOCK:
            return fn(*a, **k)
    return locked


@_alone
def info(pdf: bytes) -> dict[str, Any]:
    import pypdfium2 as pdfium
    doc = _open(pdf, pdfium)
    try:
        return {"pages": [{"w": w, "h": h} for w, h in (doc[i].get_size() for i in range(min(len(doc), 500)))]}
    finally:
        doc.close()


def _open(pdf: bytes, pdfium: Any) -> Any:  # noqa: ANN401
    if len(pdf) > MAX:
        raise ValueError("This PDF is too big (over 100 MB).")
    try:
        return pdfium.PdfDocument(pdf)
    except pdfium.PdfiumError:
        raise ValueError("This PDF cannot be opened. Is it protected with a password?") from None


@_alone
def picture(pdf: bytes, page: int, width: int = 1400) -> bytes:
    import pypdfium2 as pdfium
    doc = _open(pdf, pdfium)
    try:
        if not 0 <= page < len(doc):
            raise KeyError(page)
        p = doc[page]
        im = p.render(scale=min(max(width, 200), 2400) / p.get_size()[0], may_draw_forms=True).to_pil().convert("RGB")
        b = io.BytesIO()
        im.save(b, "JPEG", quality=85)
        return b.getvalue()
    finally:
        doc.close()


def _num(x: Any) -> float:  # noqa: ANN401
    v = float(x)
    if not -0.1 <= v <= 1.1:
        raise ValueError("a point is outside the page")
    return v


@_alone
def stamp(pdf: bytes, marks: list[dict[str, Any]]) -> bytes:
    """marks: {page, kind: "ink", lines: [[[x,y],...],...], width} | {page, kind: "text", x, y, size, text} (size = part of the page height)
    | {page, kind: "tick", x, y, size}."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as c
    if not marks:
        raise ValueError("Nothing was written yet.")
    doc = _open(pdf, pdfium)
    try:
        font = None
        touched = set()
        for m in marks[:2000]:
            n = int(m.get("page") or 0)
            if not 0 <= n < len(doc):
                raise ValueError("that page does not exist")
            page = doc[n]
            w, h = page.get_size()
            turn = page.get_rotation()
            x0, y0, x1, y1 = page.get_cropbox()

            def at(x: Any, y: Any) -> tuple[float, float]:  # noqa: ANN401 - what the eye sees -> the page's own axes
                X, Y = _num(x) * w, (1 - _num(y)) * h                                  # noqa: B023
                return {0: (x0 + X, y0 + Y), 90: (x1 - Y, y0 + X), 180: (x1 - X, y1 - Y), 270: (x0 + Y, y1 - X)}[turn]  # noqa: B023

            def line(pts: list[Any], width: float) -> None:
                if not pts:
                    return
                if len(pts) == 1:
                    pts = [pts[0], [pts[0][0] + .0005, pts[0][1]]]
                o = c.FPDFPageObj_CreateNewPath(*at(*pts[0][:2]))
                for q in pts[1:]:
                    c.FPDFPath_LineTo(o, *at(*q[:2]))
                c.FPDFPageObj_SetStrokeColor(o, *DARK, 255)
                c.FPDFPageObj_SetStrokeWidth(o, width * w)                             # noqa: B023
                c.FPDFPageObj_SetLineCap(o, c.FPDF_LINECAP_ROUND)
                c.FPDFPageObj_SetLineJoin(o, c.FPDF_LINEJOIN_ROUND)
                c.FPDFPath_SetDrawMode(o, c.FPDF_FILLMODE_NONE, True)
                c.FPDFPage_InsertObject(page, o)                                       # noqa: B023
            kind = m.get("kind")
            if kind == "ink":
                for pts in (m.get("lines") or [])[:3000]:
                    line(pts[:5000], max(.0005, min(float(m.get("width") or .003), .03)))
            elif kind == "tick":
                s, x, y = max(.005, min(float(m.get("size") or .02), .2)), float(m["x"]), float(m["y"])
                sx = s * h / w
                line([[x, y + s * .55], [x + sx * .35, y + s * .9], [x + sx, y]], .003)
            elif kind == "text":
                if font is None:
                    font = _font(doc, c)
                size = max(.006, min(float(m.get("size") or .016), .2)) * h
                for i, t in enumerate(str(m.get("text") or "")[:4000].split("\n")[:200]):
                    if not t.strip():
                        continue
                    o = c.FPDFPageObj_CreateTextObj(doc, font, size)
                    raw = (t + "\0").encode("utf-16-le")
                    buf = ctypes.create_string_buffer(raw, len(raw))
                    c.FPDFText_SetText(o, ctypes.cast(buf, ctypes.POINTER(c.FPDF_WCHAR)))
                    c.FPDFPageObj_SetFillColor(o, *DARK, 255)
                    px, py = at(m["x"], min(1.1, float(m["y"]) + (i * 1.25 + .8) * size / h))
                    a, b = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[turn]
                    c.FPDFPageObj_Transform(o, a, b, -b, a, px, py)
                    c.FPDFPage_InsertObject(page, o)
            else:
                raise ValueError("unknown mark")
            touched.add(n)
            if not c.FPDFPage_GenerateContent(page):
                raise ValueError("the page could not be written")
        out = io.BytesIO()
        doc.save(out)
        return out.getvalue()
    finally:
        doc.close()


def _font(doc: Any, c: Any) -> Any:  # noqa: ANN401
    """A font of this computer with every European letter; the built-in one knows only the western ones."""
    from pathlib import Path
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/mnt/c/Windows/Fonts/arial.ttf"):
        if Path(f).is_file():
            raw = Path(f).read_bytes()
            arr = (ctypes.c_uint8 * len(raw)).from_buffer_copy(raw)
            got = c.FPDFText_LoadFont(doc, arr, len(raw), c.FPDF_FONT_TRUETYPE, True)
            if got:
                return got
    return c.FPDFText_LoadStandardFont(doc, b"Helvetica")
