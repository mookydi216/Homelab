#!/bin/sh
# Homelab retro-sync: wakes wifi (if it isn't already up), runs one sync against the Homelab server,
# then turns wifi back off to save battery. Meant to run from cron every 15-30 minutes on a
# dArkOS/ArkOS-family handheld (R36H, R36S, ...). For a systemd-based handheld (Armada OS/ROCKNIX,
# Steam Deck) use homelab-retro-sync.service + .timer instead - systemd doesn't need the on/off
# dance here, NetworkManager/iwd keep wifi power-managed on their own.
#
# Install (as the user that will run RetroArch, NOT root):
#   crontab -e
#   */20 * * * * /path/to/retro-sync.sh >> /path/to/retro-sync.log 2>&1
#
# The wifi on/off commands below are best-effort and vary by firmware build; if yours differs,
# edit WIFI_UP/WIFI_DOWN (or just leave wifi always on and comment the down call out - still far
# better than a human remembering to sync manually).
#
# Before waking wifi at all, this asks the client whether the current hour has historically seen
# real play (should-sync, O): once it has ~10 samples it starts skipping wifi-wake entirely during
# hours that have never had a save pushed, which is the actual power saving - not just skipping
# the network call after wifi is already up. A device that's been quiet for over 2h still gets
# checked anyway, so a changed routine isn't stuck being skipped forever.

set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${PYTHON:-python3}"
LOG() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

# `if VAR=$(cmd)` (not a bare assignment) so a nonzero should-sync doesn't trip `set -e` here.
if SHOULD_REASON=$("$PY" "$HERE/retro-sync-client.py" should-sync 2>&1); then
    SHOULD_CODE=0
else
    SHOULD_CODE=$?
fi
LOG "should-sync: $SHOULD_REASON"
if [ "$SHOULD_CODE" -ne 0 ]; then
    exit 0
fi

wifi_up() {
    # dArkOS/ArkOS commonly ships one of these; try each, ignore failures.
    (command -v nmcli >/dev/null 2>&1 && nmcli radio wifi on) 2>/dev/null \
        || (command -v connmanctl >/dev/null 2>&1 && connmanctl enable wifi) 2>/dev/null \
        || ip link set wlan0 up 2>/dev/null \
        || true
    # Give the interface a few seconds to associate with a known network before we try the server.
    i=0
    while [ "$i" -lt 15 ]; do
        ip route get 1.1.1.1 >/dev/null 2>&1 && break
        sleep 1
        i=$((i + 1))
    done
}

wifi_down() {
    (command -v nmcli >/dev/null 2>&1 && nmcli radio wifi off) 2>/dev/null \
        || (command -v connmanctl >/dev/null 2>&1 && connmanctl disable wifi) 2>/dev/null \
        || ip link set wlan0 down 2>/dev/null \
        || true
}

ALREADY_UP=0
ip route get 1.1.1.1 >/dev/null 2>&1 && ALREADY_UP=1

if [ "$ALREADY_UP" -eq 0 ]; then
    LOG "waking wifi"
    wifi_up
fi

if ip route get 1.1.1.1 >/dev/null 2>&1; then
    LOG "syncing"
    "$PY" "$HERE/retro-sync-client.py" sync || LOG "sync failed (see output above)"
else
    LOG "no network reachable - skipped this cycle"
fi

# 2026-12-18 (owner: "EmulationStation keeps going to a black screen and reloading"): on the R36H the Wi-Fi is a USB
# chip - switching its radio off/on made it drop and come back, dArkOS reacted (Wi-Fi tool, gptokeyb, the menus), and the
# handheld kept vanishing from the network. Wi-Fi is now left as the owner set it; sleeping it is opt-in:
#   touch "$HERE/.wifi-sleep"
if [ "$ALREADY_UP" -eq 0 ] && [ -f "$HERE/.wifi-sleep" ]; then
    LOG "sleeping wifi"
    wifi_down
fi
