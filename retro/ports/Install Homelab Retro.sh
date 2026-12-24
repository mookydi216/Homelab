#!/usr/bin/env bash
# Click-to-run copy for dArkOS/ArkOS's EmulationStation "Ports" menu.
#
# Where this goes: copy this ONE file into your existing /roms2/ports/ (or /roms/ports/) folder -
# it's separate from the rest of the Homelab Retro files on purpose, because ES only scans that
# fixed `ports` folder for launchable scripts, wherever you put everything else.
#
# It finds the rest of the package itself - it doesn't need to know or guess the folder name you
# copied it under. It looks, in order: right next to where you put THIS file (a sibling folder, if
# you copied the whole package next to `ports/`), your home folder, then any mounted SD card/USB
# drive. If none of that works, run `sh install.sh` yourself from wherever you did put it.
#
# First click: runs the installer (asks for your server + password, sets everything up), then
# drops straight into the on-device menu. Every click after that: re-confirms setup (cheap, safe
# to repeat) and opens the menu - one icon for both "set this up" and "use it".
set -e
HERE_PORTS="$(cd "$(dirname "$0")" && pwd)"

find_retro_dir() {
    for base in "$HERE_PORTS/.." "$HERE_PORTS/../.." "$HOME" /roms2 /roms /run/media/* /run/media/*/* /media/* /media/*/* /storage/emulated/0 /storage/*; do
        [ -d "$base" ] || continue
        hit=$(find "$base" -maxdepth 3 -iname retro-sync-client.py 2>/dev/null | head -1)
        [ -n "$hit" ] && { dirname "$hit"; return 0; }
    done
    return 1
}

HOMELAB_RETRO_DIR="$(find_retro_dir || true)"
if [ -z "$HOMELAB_RETRO_DIR" ]; then
    echo "Can't find retro-sync-client.py anywhere near here, in your home folder, or on a mounted SD card."
    echo "Copy the rest of this package somewhere first (see RETRO-GUIDE.md), then run: sh install.sh"
    read -r -p "press enter to exit"
    exit 1
fi
cd "$HOMELAB_RETRO_DIR"
sh install.sh
if python3 -c "import pygame" 2>/dev/null; then
    python3 retro-gui.py --fullscreen
else
    python3 retro-sync-client.py menu
fi
echo
read -r -p "press enter to return to EmulationStation"
