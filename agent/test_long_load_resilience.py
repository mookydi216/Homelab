"""2026-11-26 owner request: a slow audiobook lookup must not occupy the agent event loop.

The watchdog probes `/lan/hello`; if filesystem work blocks the loop, a long book can look like a dead
agent and trigger a whole-service restart. These tests check that the event loop keeps running while a
lookup is deliberately slow.
"""

import asyncio
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import patch


class Req:
    headers: dict = {}


def _routes():
    import server_app
    server_app.load_routes()
    import routes_library as rl
    return rl


def _slow(path: Path, delay: float = 0.30):
    started = threading.Event()

    def lookup(*_args, **_kwargs):
        started.set()
        time.sleep(delay)   # stands in for a cold audiobook index walk
        return path

    return lookup, started


def _watch(started: threading.Event):
    """Returns a coroutine that finishes as soon as the slow worker has actually started."""
    async def tick():
        loop = asyncio.get_running_loop()
        while not started.is_set():
            await asyncio.sleep(0)
        return loop.time()
    return tick()


def test_audiobook_read_keeps_event_loop_free(tmp_path):
    rl = _routes()
    audio = tmp_path / "Audiobook.m4b"
    audio.write_bytes(b"abcdefgh")
    lookup, started = _slow(audio)

    async def scenario():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with patch.object(rl.library, "find_audiobook", lookup):
            response, tick_at = await asyncio.gather(
                rl.audiobook_read(Req(), "0123456789abcdef", length=4), _watch(started)
            )
        return loop.time() - t0, tick_at - t0, response

    total, tick_after, response = asyncio.run(scenario())
    assert response.body == b"abcd"
    assert tick_after < 0.10, f"event loop waited {tick_after:.3f}s for a slow audiobook lookup"
    assert total >= 0.25


def test_book_audio_read_keeps_event_loop_free(tmp_path):
    rl = _routes()
    audio = tmp_path / "Book.m4b"
    audio.write_bytes(b"abcdefgh")
    lookup, started = _slow(audio)

    async def scenario():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with patch.object(rl.library, "find", lookup):
            response, tick_at = await asyncio.gather(
                rl.book_audio_read(Req(), "0123456789abcdef", length=3), _watch(started)
            )
        return loop.time() - t0, tick_at - t0, response

    total, tick_after, response = asyncio.run(scenario())
    assert response.body == b"abc"
    assert tick_after < 0.10, f"event loop waited {tick_after:.3f}s for a slow book lookup"
    assert total >= 0.25


def test_audiobook_list_owner_lookup_keeps_event_loop_free(tmp_path):
    rl = _routes()
    audio = tmp_path / "Bare.m4b"
    audio.write_bytes(b"abcdefgh")
    lookup, started = _slow(audio)
    items = [{"id": "0123456789abcdef", "title": "Bare", "size": 8}]

    async def scenario():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with patch.object(rl.library, "audiobooks", lambda _force=False: items), \
             patch.object(rl.library, "find_audiobook", lookup), \
             patch.object(rl, "_audio_owners", lambda: {}), \
             patch.object(rl.book_meta, "all", lambda: {}):
            result, tick_at = await asyncio.gather(
                rl.audiobooks_list(Req()), _watch(started)
            )
        return loop.time() - t0, tick_at - t0, result

    total, tick_after, result = asyncio.run(scenario())
    assert result["items"][0]["id"] == items[0]["id"]
    assert tick_after < 0.10, f"event loop waited {tick_after:.3f}s for the audiobook list"
    assert total >= 0.25


def test_library_play_keeps_event_loop_free(tmp_path):
    rl = _routes()
    movie = tmp_path / "Film.mp4"
    movie.write_bytes(b"abcdefgh")
    lookup, started = _slow(movie)

    async def scenario():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with patch.object(rl.library, "find", lookup):
            result, tick_at = await asyncio.gather(
                rl.library_play(Req(), "movies", "0123456789abcdef"), _watch(started)
            )
        return loop.time() - t0, tick_at - t0, result

    total, tick_after, result = asyncio.run(scenario())
    assert result["name"] == movie.name and result["size"] == 8
    assert tick_after < 0.10, f"event loop waited {tick_after:.3f}s for a slow film lookup"
    assert total >= 0.25


def test_library_read_keeps_event_loop_free(tmp_path):
    rl = _routes()
    movie = tmp_path / "Film.mp4"
    movie.write_bytes(b"abcdefgh")
    lookup, started = _slow(movie)

    async def scenario():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with patch.object(rl.library, "find", lookup):
            response, tick_at = await asyncio.gather(
                rl.library_read(Req(), "movies", "0123456789abcdef", offset=1, length=4), _watch(started)
            )
        return loop.time() - t0, tick_at - t0, response

    total, tick_after, response = asyncio.run(scenario())
    assert response.body == b"bcde"
    assert tick_after < 0.10, f"event loop waited {tick_after:.3f}s for a slow film read"
    assert total >= 0.25


def test_library_pages_keep_event_loop_free(tmp_path):
    rl = _routes()
    chapter = tmp_path / "Chapter.cbz"
    with zipfile.ZipFile(chapter, "w") as z:
        z.writestr("001.jpg", b"not-a-real-image")
    lookup, started = _slow(chapter)

    async def scenario():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with patch.object(rl.library, "find", lookup), patch.object(rl.hot_cache, "get", lambda p: p):
            result, tick_at = await asyncio.gather(
                rl.library_pages(Req(), "books", "0123456789abcdef"), _watch(started)
            )
        return loop.time() - t0, tick_at - t0, result

    total, tick_after, result = asyncio.run(scenario())
    assert result["count"] == 1 and result["size"] == chapter.stat().st_size
    assert tick_after < 0.10, f"event loop waited {tick_after:.3f}s for a slow chapter lookup"
    assert total >= 0.25


def test_longstore_auto_keeps_event_loop_free():
    import routes_longstore as rl

    class BodyReq(Req):
        async def json(self):
            return {"kind": "books", "on": True}

    hold = threading.Event()
    release = threading.Event()

    def hold_lock():
        with rl._lock:
            hold.set()
            release.wait(2)

    worker = threading.Thread(target=hold_lock, daemon=True)
    worker.start()
    assert hold.wait(1)

    async def scenario():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with patch.object(rl, "_gate", lambda *_args, **_kwargs: None), \
             patch.object(rl, "load", lambda: {"auto": {"books": False}}), \
             patch.object(rl, "save", lambda _d: None):
            result, ticks_at = await asyncio.gather(
                rl.longstore_auto(BodyReq()),
                _ticks(),
            )
        return loop.time() - t0, ticks_at - t0, result

    try:
        total, ticks_after, result = asyncio.run(scenario())
    finally:
        release.set()
        worker.join(timeout=2)
    assert result["auto"]["books"] is True
    assert total >= 0.25
    assert ticks_after < 0.10, f"event loop waited {ticks_after:.3f}s for a long-storage lock"


async def _ticks(count: int = 8):
    """Finishes promptly if (and only if) the event loop stays responsive while a worker waits."""
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    for _ in range(count):
        await asyncio.sleep(0.005)
    return loop.time()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn(Path(__file__).resolve().parent / ".test-long-load")
    print(f"{len(fns)}/{len(fns)} long-load resilience tests passed")
