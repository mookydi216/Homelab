"""seed_pack.py: everything beside config.toml goes into the sealed extras and comes back on a new
machine with no question asked; nothing outside the known names is ever written.
Run: python test_seed_pack.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import fleet_export
import seed_pack as sp


def test_round_trip_with_key_file() -> None:
    with tempfile.TemporaryDirectory() as t:
        old, new, seed = Path(t) / "old", Path(t) / "new", Path(t) / "drive" / "seed"
        (old / "books-state" / "anna").mkdir(parents=True)
        (old / "thumbs").mkdir()
        new.mkdir()
        (old / "config.toml").write_text('name = "pc"\nsteam_id = "7656"\ntunnel_token = "eyJ"\n')
        (old / "device-keys.json").write_text('{"k": 1}')
        (old / "alerts.json").write_text('{"rules": []}')
        (old / "mesh.db").write_bytes(b"SQLite format 3\x00" + bytes(range(200)))
        (old / "books-state" / "anna" / "pos.json").write_text('{"p": 12}')
        (old / "thumbs" / "cache.jpg").write_bytes(b"x")          # a cache: stays behind
        (old / "agent.log").write_text("noise")                   # so does a log
        (old / "metrics.db").write_bytes(b"history")
        fleet = {"config.toml": old / "config.toml", "device-keys.json": old / "device-keys.json", "pen-token.txt": old / "pen-token.txt"}
        info = sp.write_seed(old, fleet, seed)
        assert sorted(info["identity"]) == ["config.toml", "device-keys.json"]
        assert sorted(info["extras"]) == ["alerts.json", "books-state/anna/pos.json", "mesh.db"]
        key = sp.read_key(seed)
        assert len(key) >= 24 and b"steam_id" not in (seed / "fleet.hlfe").read_bytes() and b"eyJ" not in (seed / "fleet.hlfe").read_bytes()
        assert fleet_export.import_bundle(seed / "fleet.hlfe", key)["config.toml"].startswith(b'name = "pc"')
        # onto the new machine: its own alerts.json is replaced (and handed to `keep` first)
        (new / "alerts.json").write_text("mine")
        kept: list[str] = []
        written = sp.restore_extras(seed, new, key, keep=lambda p: kept.append(p.name))
        assert sorted(written) == ["alerts.json", "books-state/anna/pos.json", "mesh.db"] and kept == ["alerts.json"]
        assert (new / "mesh.db").read_bytes() == (old / "mesh.db").read_bytes()
        assert (new / "books-state" / "anna" / "pos.json").read_text() == '{"p": 12}'
        assert not (new / "thumbs").exists() and not (new / "metrics.db").exists()
        # again: nothing changes, nothing is rewritten
        assert sp.restore_extras(seed, new, key) == []
        # without the key file the sealed files open for nobody
        (seed / sp.KEY_NAME).unlink()
        try:
            sp.read_key(seed)
        except ValueError:
            pass
        else:
            raise AssertionError("opened without a key")
        try:
            sp.restore_extras(seed, new, "wrong-key")
        except ValueError:
            pass
        else:
            raise AssertionError("opened with the wrong key")


def test_only_known_names_are_written() -> None:
    base = Path("/srv/agent")
    assert sp.safe_target(base, "alerts.json") == base / "alerts.json"
    assert sp.safe_target(base, "dns/lists/a.txt") == base / "dns" / "lists" / "a.txt"
    for bad in ("agent.py", "config.toml", "../x", "dns/../../x", "/etc/passwd", "venv/bin/python", "C:/x", "dns\\..\\..\\x", "", "dns//x"):
        assert sp.safe_target(base, bad) is None, bad
    with tempfile.TemporaryDirectory() as t:                      # a bundle carrying a stray name: skipped
        d = Path(t)
        (d / "src").mkdir()
        (d / "src" / "evil.py").write_text("print(1)")
        (d / "src" / "albums.json").write_text("[]")
        fleet_export.export_bundle({"agent.py": d / "src" / "evil.py", "../up.txt": d / "src" / "evil.py", "albums.json": d / "src" / "albums.json"},
                                   d / "extras.hlfe", "k" * 24)
        (d / "new").mkdir()
        assert sp.restore_extras(d, d / "new", "k" * 24) == ["albums.json"]
        assert sorted(p.name for p in (d / "new").iterdir()) == ["albums.json"] and not (d / "up.txt").exists()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("  ok ", fn.__name__)
    print(f"\n{len(fns)}/{len(fns)} seed-pack tests passed")
