"""State of the clipboard tunnel, voice memos and photo search (no route imports: the background loop and routes share it)."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import clipboard as clipboard_mod
import library as library_mod
import memos as memos_mod
import photo_index
import smart
from server_config import CFG, CONFIG_PATH, TOKEN

D = CONFIG_PATH.parent
CLOUD_ROOT = Path(os.environ.get("HOMELAB_CLOUD", str(CFG.get("cloud_root", D / "cloud"))))
NOTES_DIR = Path(os.path.expanduser(str(CFG.get("notes_dir") or (D / "notes"))))

clip = clipboard_mod.Clipboard(D / "clipboard.enc", TOKEN)
memos = memos_mod.Memos(D / "memos")
photos = photo_index.Index(D / "photos.db")
OWNER = "_owner"
_state = {"scan": 0.0, "tag": 0.0, "busy": False}


def _custom_roots() -> dict[str, Path]:
    try:
        import sync_dest as _sd
        return _sd.DestStore(D / "sync-dest.json", CLOUD_ROOT).all_roots()
    except Exception:  # noqa: BLE001 - a broken file must never stop the photo scan
        return {}


def photo_roots() -> list[tuple[str, Path]]:
    """Each account's cloud folder, plus any extra folders in config.toml: [photos] folders = ["D:/Pictures"]."""
    roots = []
    custom = _custom_roots()
    if CLOUD_ROOT.is_dir():
        roots += [(p.name, p) for p in CLOUD_ROOT.iterdir() if p.is_dir() and not p.name.startswith((".", "_")) and p.name not in custom]
    roots += [(k, p) for k, p in custom.items() if p.is_dir()]   # accounts whose folder a manager moved to another drive/folder
    for f in (CFG.get("photos") or {}).get("folders", []):
        if Path(f).is_dir():
            roots.append((OWNER, Path(f)))
    return roots


_TASKS: set[asyncio.Task] = set()


def _spawn(fn, label: str, on_error=None) -> None:  # noqa: ANN001
    """Run one blocking job in a thread WITHOUT the caller waiting for it (single flight through _state["busy"])."""
    async def run() -> None:
        try:
            await asyncio.to_thread(fn)
        except Exception as e:  # noqa: BLE001
            if on_error:
                on_error()
            print(f"{label}: {e}", file=sys.stderr)
        finally:
            _state["busy"] = False
    _state["busy"] = True
    t = asyncio.get_running_loop().create_task(run())
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


async def tick(n: int) -> None:
    """Every 5 s: re-read the folders now and then, and tag one picture when the tagging feature is on.
    2026-12-08: both now run in the background. The monitor loop awaited the AI's picture description (minutes on
    this CPU), so the agent's 5-second loop ran once every few minutes - alerts, backups and the media reducer stalled."""
    if _state["busy"]:
        return
    now = time.time()
    if now - _state["scan"] > 1800:
        _state["scan"] = now
        _spawn(lambda: photos.scan(photo_roots()), "photos")
        return
    if smart.compute.feature("tagging")["on"] and now - _state["tag"] > float((CFG.get("photos") or {}).get("tag_every", 15)):
        _state["tag"] = now

        def later() -> None:   # the model may be off; try again in 2 minutes
            _state["tag"] = time.time() + 120
        _spawn(tag_one, "tagging", later)


def tag_one() -> bool:
    p = photos.next_untagged()
    if p is None:
        return False
    try:
        jpeg = library_mod.image_thumb(Path(p["path"]), 512)
    except Exception:  # noqa: BLE001 - unreadable picture: do not try it again
        photos.set_tags(p["id"], [])
        return True
    r = smart.ai.describe_image("tagging", jpeg, photo_index.TAG_PROMPT)
    photos.set_tags(p["id"], photo_index.parse_tags(r["text"]))
    return True
