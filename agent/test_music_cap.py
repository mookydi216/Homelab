"""music_cap: only hi-res FLAC is converted, the original is replaced only after a verified result."""
from __future__ import annotations

import tempfile
from pathlib import Path

import music_cap as mc


def _setup(d: Path) -> Path:
    root = d / "Music"
    (root / "A").mkdir(parents=True)
    (root / "A" / "hi.flac").write_bytes(b"x" * 1000)
    (root / "A" / "cd.flac").write_bytes(b"x" * 500)
    (root / "HQ").mkdir()
    (root / "HQ" / ".homelab-hq").write_text("")
    (root / "HQ" / "keep.flac").write_bytes(b"x" * 1000)
    return root


def test_converts_only_hi_res_and_verifies() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = _setup(Path(t))

        def probe(f: Path) -> dict:
            if f.name.endswith(".homelab-cap.flac"):
                return {"codec": "flac", "rate": 44100, "bits": 24, "duration": 200.0}
            rate = 44100 if f.name == "cd.flac" else 192000
            return {"codec": "flac", "rate": rate, "bits": 24, "duration": 200.4}

        cmds = []

        def run(cmd: list[str]) -> int:
            cmds.append(cmd)
            Path(cmd[-1]).write_bytes(b"y" * 300)
            return 0

        cap = mc.MusicCap(lambda: [root], Path(t) / "state.json", probe_fn=probe, run=run, log=lambda m: None)
        assert cap.run(dry=True)["found"] == 1 and not cmds
        r = cap.run()
        assert r["converted"] == 1 and r["saved_bytes"] == 700
        assert (root / "A" / "hi.flac").read_bytes() == b"y" * 300          # replaced
        assert (root / "A" / "cd.flac").read_bytes() == b"x" * 500          # CD rate untouched
        assert (root / "HQ" / "keep.flac").read_bytes() == b"x" * 1000      # .homelab-hq never touched


def test_unverified_result_keeps_original() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = _setup(Path(t))
        probe = lambda f: {"codec": "flac", "rate": 192000, "bits": 24, "duration": 200.0}  # noqa: E731 - result still 192k

        def run(cmd: list[str]) -> int:
            Path(cmd[-1]).write_bytes(b"y")
            return 0

        cap = mc.MusicCap(lambda: [root], Path(t) / "state.json", probe_fn=probe, run=run, log=lambda m: None)
        assert cap.run()["converted"] == 0
        assert (root / "A" / "hi.flac").read_bytes() == b"x" * 1000
        assert not list(root.rglob("*.homelab-cap.flac"))
        assert cap.run()["found"] == 0                                        # not retried every day


def test_probed_once_and_changed_files_are_left_alone() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = _setup(Path(t))
        (root / "A" / "old.homelab-cap.flac").write_bytes(b"half")
        seen = []

        def probe(f: Path) -> dict:
            seen.append(f.name)
            return {"codec": "flac", "rate": 44100 if f.name != "hi.flac" else 192000, "bits": 24, "duration": 200.0}

        def run(cmd: list[str]) -> int:
            Path(cmd[-1]).write_bytes(b"y")
            (root / "A" / "hi.flac").write_bytes(b"new tags")               # the owner edits it meanwhile
            return 0

        cap = mc.MusicCap(lambda: [root], Path(t) / "state.json", probe_fn=probe, run=run, log=lambda m: None)
        assert cap.run()["converted"] == 0 and (root / "A" / "hi.flac").read_bytes() == b"new tags"
        assert not list(root.rglob("*.homelab-cap.flac"))
        seen.clear()
        cap.run(dry=True)
        assert "cd.flac" not in seen and "hi.flac" in seen
