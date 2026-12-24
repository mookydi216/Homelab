"""Cleared clipboard text, and the converter's file names and downloads. python test_clip_convert_fixes.py"""
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

import clipboard
import convert_link
import converter

D = Path(tempfile.mkdtemp(prefix="clip-convert-"))


def test_cleared_text_does_not_come_back_after_a_restart():
    c = clipboard.Clipboard(D / "clip", "t")
    c.add("o", "secret")
    c.add("o", "kept", pin=True)
    c.clear("o")
    assert [i["x"] for i in clipboard.Clipboard(D / "clip", "t").list("o")] == ["kept"]


def test_names_and_chapter_titles():
    assert converter._file_stem("AC/DC live") == "AC_DC live" and "/" not in converter._file_stem("../../x")
    assert not converter._meta("a" * 199 + "\n").endswith("\\")


def test_a_full_disk_fails_the_job_only():
    c = converter.Converter(D / "work")
    src = D / "a.txt"
    src.write_text("x")
    j = converter.Job(id="j1", owner="o", sources=[converter.Source(src, "a.txt", {})], to="pdf", op="", options={}, dest=None)
    c.work = D / "a.txt"                      # a file where the folder should be: mkdir fails
    c.run(j)
    assert j.status == "failed" and j.error


def test_result_goes_out_in_pieces():
    f = D / "film é.mp4"
    f.write_bytes(b"ab" * 1_300_000)
    sent = []

    async def send(m):
        sent.append(m)
    job = SimpleNamespace(owner="link:t", result=f)
    lc = convert_link.LinkConverter(SimpleNamespace(get=lambda i: job))
    asyncio.run(lc.handle({"method": "GET"}, None, send, "t", "result/j", {}))
    assert b"".join(m["body"] for m in sent[1:]) == f.read_bytes() and len(sent) > 3
    assert dict(sent[0]["headers"])[b"content-length"] == b"2600000"


if __name__ == "__main__":
    for n, t in list(globals().items()):
        if n.startswith("test_"):
            t()
            print("ok", n)
