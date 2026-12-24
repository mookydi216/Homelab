"""Is this computer on battery? Read from /sys (WSL shows the laptop's battery there too); no battery = never."""
from pathlib import Path

ROOT = Path("/sys/class/power_supply")


def on_battery() -> bool:
    mains, flat = [], False
    for p in ROOT.glob("*") if ROOT.is_dir() else []:
        try:
            if (p / "type").read_text().strip() == "Mains":
                mains.append((p / "online").read_text().strip() == "1")
            elif (p / "status").read_text().strip() == "Discharging":
                flat = True
        except OSError:
            pass
    return not any(mains) if mains else flat
