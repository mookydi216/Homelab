"""Install with Steam (2026-12-18). Nothing is started. Run: python test_steam_install.py"""
from __future__ import annotations
import asyncio, os, sys, tempfile
from pathlib import Path
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_monitor as hm  # noqa: E402
from fastapi import HTTPException  # noqa: E402

t = Path(tempfile.mkdtemp()); a, b = t / "Steam/steamapps", t / "Lib/steamapps"
a.mkdir(parents=True); b.mkdir(parents=True)
(a / "libraryfolders.vdf").write_text(f'"0" {{ "path"\t\t"{t / "Lib"}" }} "1" {{ "path" "Q:\\\\SteamLibrary" }}')
(a / "appmanifest_10.acf").write_text('"appid" "10"\n"name" "Done"\n"StateFlags" "4"\n"BytesToDownload" "9"\n"BytesDownloaded" "9"\n"SizeOnDisk" "5"')
(b / "appmanifest_20.acf").write_text('"appid" "20"\n"name" "Half"\n"StateFlags" "1026"\n"BytesToDownload" "200"\n"BytesDownloaded" "50"')
s = hm.Steam(); s.root, s.wsl = t / "Steam", True
assert Path("/mnt/q/SteamLibrary/steamapps") in s.libraries()
assert [g["n"] for g in s.games()] == ["Done", "Half"]
assert s.app_state("20") == {"present": True, "flags": 1026, "to": 200, "done": 50} and not s.app_state("30")["present"]
opened = []
s._open_on_windows = opened.append
asyncio.run(s.install("1150690")); asyncio.run(s.launch("10"))
assert opened == ["steam://install/1150690", "steam://rungameid/10"]
for bad in ("1;calc", "", "1 2", "'x'"):
    try:
        asyncio.run(s.install(bad)); raise SystemExit("accepted " + bad)
    except HTTPException as e:
        assert e.status_code == 400
print("steam install tests passed")
