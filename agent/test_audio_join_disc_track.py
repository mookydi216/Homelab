"""Owner 2026-11-26: disc-track audiobook names must join in disc/track order.

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_audio_join_disc_track.py
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import audio_join


def test_disc_track_files_join_as_one_book_in_order(tmp_path: Path, monkeypatch: Any) -> None:
    names = ["02-08-Chapter 4.mp3", "02-09-Vogon Bureaucruiser Class 1 2.mp3", "03-01-If the planning.mp3"]
    found, paths = [], {}
    for i, name in enumerate(names):
        p = tmp_path / name
        p.write_bytes(b"mp3" * (i + 1))
        bid = f"part{i}"
        paths[bid] = p
        found.append({"id": bid, "title": name[:-4], "folder": "Hitchhiker", "ext": "mp3", "size": p.stat().st_size})

    queued: list[tuple[Any, ...]] = []
    monkeypatch.setattr(audio_join, "_enqueue", lambda *args: queued.append(args))

    got = audio_join.group(tmp_path, found, paths, tmp_path / "joined",
                           lambda _root, _rel: "gid", lambda: None)
    assert got == found                     # no output exists yet: keep showing the parts
    assert len(queued) == 1
    gid, files, title, out, sig, _ = queued[0]
    assert gid == "gid" and title == "Hitchhiker" and out.suffix == ".mp3" and sig
    assert [p.name for p in files] == names


def test_plain_leading_number_still_uses_one_part_number(tmp_path: Path) -> None:
    assert audio_join._DISC_TRACK.match("01 - Arrival") is None
    assert audio_join._DISC_TRACK.match("Track 02") is None
    assert audio_join._DISC_TRACK.match("02-08-Chapter 4") is not None
    assert audio_join.split_part("Rendezvous With Rama 03-16") == ("Rendezvous With Rama", 3)
