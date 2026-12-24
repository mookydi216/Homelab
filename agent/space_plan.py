"""A2: a space plan instead of a bare "disk full soon" warning.

`build(items, need_gb)` takes candidate items [{id, label, bytes, safe(bool), action}] and returns the plan: safe items largest
first until `need_gb` is covered, with a one-line "free 18 GB: ..." text. Nothing is removed here - every item is an action the
owner taps. `candidates()` (below) describes where to look; sizes come from the caller so this stays testable.
Tests: test_space_plan.py.
"""

from __future__ import annotations

from typing import Any

SOURCES = (
    ("encode_tmp", "Temporary encode files", "free_encode_tmp"),
    ("docker_prune", "Docker dangling images and build cache", "docker_prune"),
    ("old_backups", "Agent backups older than 30 days (/tmp/opencode/backups, /fast/opencode/backups)", "prune_agent_backups"),
    ("hdd_old", "*.hdd-old copies after the SSD moves", "remove_hdd_old"),
    ("gradle", "Gradle caches on /fast not used for 60 days", "prune_gradle"),
    ("torrent_copies", "Torrent copies of already imported media", "reclaim_torrents"),
    ("longstore", "Long-storage proposals (asks per item)", "longstore_review"),
)


def fmt(b: int) -> str:
    return f"{b / 2**30:.1f} GB" if b >= 2**30 else f"{b / 2**20:.0f} MB"


def build(items: list[dict[str, Any]], need_gb: float = 20.0) -> dict[str, Any]:
    safe = sorted((i for i in items if i.get("safe", True) and int(i.get("bytes") or 0) > 0), key=lambda i: -int(i["bytes"]))
    chosen, total = [], 0
    for i in safe:
        chosen.append(i)
        total += int(i["bytes"])
        if total >= need_gb * 2**30:
            break
    text = f"free {fmt(total)}: " + ", ".join(f"{i['label'].split(' (')[0]} {fmt(int(i['bytes']))}" for i in chosen) if chosen else "nothing safe to free automatically"
    return {"items": chosen, "total": total, "text": text, "enough": total >= need_gb * 2**30}
