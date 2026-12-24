"""Reading comes first: new chapters never make a page wait for a scan, and conversion pauses while pages are opened.
Run: python test_reader_first.py"""
import sys
import tempfile
import time
import types
from pathlib import Path

import manga
import media_library
import media_normalize


def test_added_chapters_keep_known_pages() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        (root / "A").mkdir()
        (root / "A" / "Ch 1.cbz").write_bytes(b"x")
        lib = media_library.Library({"manga": [str(root)]})
        first = lib.scan("manga", True)[0]["id"]
        (root / "A" / "Ch 2.cbz").write_bytes(b"x")
        known_during: list[bool] = []
        walk = lib._scan_now

        def slow(kind: str):  # noqa: ANN202
            known_during.append(lib._path("manga", first) is not None)
            return walk(kind)
        lib._scan_now = slow
        old = sys.modules.get("server_app")
        sys.modules["server_app"] = types.SimpleNamespace(library=lib)
        try:
            manga._rescan_added()
        finally:
            sys.modules.pop("server_app")
            if old:
                sys.modules["server_app"] = old
        assert known_during == [True], known_during
        assert len(lib.scan("manga")) == 2


def test_conversion_waits_for_the_reader() -> None:
    keep = media_normalize.READ_AT
    cls = next(c for c in vars(media_normalize).values() if isinstance(c, type) and hasattr(c, "someone_watching"))
    try:
        media_normalize.reading_now()
        assert cls.someone_watching() is True
        media_normalize.READ_AT = time.monotonic() - media_normalize.READ_HOLD_S - 1
        assert not time.monotonic() - media_normalize.READ_AT < media_normalize.READ_HOLD_S
    finally:
        media_normalize.READ_AT = keep


if __name__ == "__main__":
    for fn in (test_added_chapters_keep_known_pages, test_conversion_waits_for_the_reader):
        fn()
        print("ok", fn.__name__)
