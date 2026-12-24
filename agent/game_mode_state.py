"""Is a game running on this computer right now? (game_mode.py writes game-mode.json.)"""
import jsonfile
from server_config import CONFIG_PATH


def playing() -> bool:
    return bool((jsonfile.load(CONFIG_PATH.parent / "game-mode.json", {}) or {}).get("playing"))


def held() -> set[str]:
    """Containers stopped on purpose: by game mode or because memory was short."""
    d = CONFIG_PATH.parent
    return set((jsonfile.load(d / "game-mode.json", {}) or {}).get("held") or []) | set((jsonfile.load(d / "memory-guard.json", {}) or {}).get("parked") or [])
