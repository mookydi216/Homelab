"""MEDIA-10: audiobook chunk reads resolve the file once per library generation.

Run directly with the agent venv, or through pytest (the body runs in a subprocess so its temporary
config cannot leak into other tests).
"""
from __future__ import annotations

import subprocess
import sys


def test_audio_locate_cache_script() -> None:
    subprocess.run([sys.executable, __file__], check=True, timeout=120)


def main() -> None:
    import os
    import tempfile
    from pathlib import Path

    TMP = Path(tempfile.mkdtemp())
    (TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
    os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
    os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
    os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
    os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
    os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")
    os.environ["HOMELAB_FILES_INDEX"] = "0"

    import routes_library as rl  # noqa: PLC0415

    audio = TMP / "And Another Thing.mp3"
    audio.write_bytes(b"x" * 1234)

    class FakeLibrary:
        version = 1
        calls = 0

        def find(self, kind: str, iid: str):  # noqa: ANN001, ANN202
            assert kind == "books" and iid == "book-1"
            type(self).calls += 1
            return None

        def find_audiobook(self, iid: str):  # noqa: ANN001, ANN202
            assert iid == "book-1"
            return audio

        def scan_version(self, kind: str) -> int:  # noqa: ANN001
            assert kind == "books"
            return type(self).version

    old = rl.library
    rl.library = FakeLibrary()  # type: ignore[assignment]
    try:
        assert rl._audio_locate_cached("book-1", "") == (audio, 1234)
        assert FakeLibrary.calls == 1
        rl._audio_locate_cached("book-1", "")
        assert FakeLibrary.calls == 1, "repeated chunks must reuse the resolved path"

        FakeLibrary.version = 2
        assert rl._audio_locate_cached("book-1", "")[1] == 1234
        assert FakeLibrary.calls == 2, "a library rescan invalidates the cache"

        audio.unlink()
        try:
            rl._audio_locate_cached("book-1", "")
            raise AssertionError("a deleted file must not be served from a stale cache entry")
        except rl.HTTPException as exc:
            assert exc.status_code == 404
    finally:
        rl.library = old  # type: ignore[assignment]
    print("audiobook locate cache tests passed")


if __name__ == "__main__":
    main()
